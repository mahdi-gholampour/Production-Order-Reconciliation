"""Loopback HTML views and form actions over the shared service."""

from decimal import Decimal
from hmac import compare_digest
from io import BytesIO
from uuid import uuid4

from flask import Flask, abort, flash, redirect, render_template, request, send_file, session, url_for

from .cases import RESOLUTION_LABELS, ROLES
from .repository import BusyWrite, ReconciliationError
from .validation import RULE_VERSION, is_loopback, kg


def create_app(service):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=uuid4().hex,
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"],
        MAX_CONTENT_LENGTH=64_000,
    )

    @app.before_request
    def verify_request():
        if not is_loopback(request.remote_addr or ""):
            abort(403)
        if request.method == "POST":
            expected = session.get("csrf_token", "")
            supplied = request.form.get("csrf", "")
            if not expected or not compare_digest(expected.encode(), supplied.encode()):
                abort(400, description="Form session expired. Reload the page and submit again.")

    @app.context_processor
    def present():
        if "csrf_token" not in session:
            session["csrf_token"] = uuid4().hex
        return {
            "csrf_token": session["csrf_token"], "command_key": uuid4().hex,
            "actors": ROLES, "resolution_labels": RESOLUTION_LABELS, "rule_version": RULE_VERSION,
        }

    app.add_template_filter(lambda value: kg(value) if value is not None else "Awaiting eligible evidence", "kg")

    @app.template_filter()
    def signed_kg(value):
        if value is None:
            return "—"
        return f"+{kg(value)}" if value >= 0 else kg(value)

    @app.template_filter()
    def limit_kg(value, percent):
        return f"{Decimal(value) * percent / 100000:,.3f}" if value % 100 == 0 else (
            f"{Decimal(value) * percent / 100000:,.5f}".rstrip("0")
        )

    @app.get("/")
    def queue():
        state = request.args.get("state", "active")
        items = [case for case in service.queue() if (case["state"] == "RESOLVED") == (state == "resolved")]
        return render_template("queue.html", items=items, filter_state=state)

    @app.get("/orders")
    def orders():
        return render_template("orders.html", orders=service.orders())

    def order_view(site, order, error=None, status=200):
        item = service.order(site, order)
        if not item:
            abort(404)
        return render_template("order.html", item=item, error=error), status

    @app.get("/orders/<site>/<order>")
    def order_detail(site, order):
        return order_view(site, order)

    @app.post("/orders/<site>/<order>/approve")
    def approve(site, order):
        try:
            service.approve(
                site, order, generation=request.form.get("generation", type=int),
                actor=request.form.get("actor"), reason=request.form.get("reason"),
                key=request.form.get("key"),
            )
        except ReconciliationError as error:
            return order_view(site, order, str(error), 503 if isinstance(error, BusyWrite) else 409)
        flash("Settlement approved. The current export now includes this version.")
        return redirect(url_for("order_detail", site=site, order=order), code=303)

    def case_view(case_id, error=None, status=200):
        item = service.case(case_id)
        if not item:
            abort(404)
        return render_template("case.html", item=item, error=error), status

    @app.get("/cases/<int:case_id>")
    def case_detail(case_id):
        return case_view(case_id)

    @app.post("/cases/<int:case_id>/review")
    def review(case_id):
        try:
            raw_evidence = request.form.get("evidence")
            evidence = request.form.get("evidence", type=int)
            if raw_evidence and evidence is None:
                raise ReconciliationError("Select a valid source receipt.")
            result = service.review(
                case_id, token=request.form.get("token"), actor=request.form.get("actor"),
                action=request.form.get("action"), reason=request.form.get("reason"),
                key=request.form.get("key"), evidence=evidence,
            )
        except ReconciliationError as error:
            return case_view(case_id, str(error), 503 if isinstance(error, BusyWrite) else 409)
        flash("Case resolved." if result["state"] == "RESOLVED" else "Case moved to review.")
        return redirect(url_for("case_detail", case_id=case_id), code=303)

    @app.get("/sources/<int:seq>")
    def source_detail(seq):
        item = service.source(seq)
        if not item:
            abort(404)
        return render_template("source.html", item=item)

    @app.get("/sources/<source>/<message>")
    def message_detail(source, message):
        item = service.source_by_message(source, message)
        if not item:
            abort(404)
        return redirect(url_for("source_detail", seq=item["seq"]))

    @app.get("/orders/<site>/<order>/settlements/<int:version>")
    def settlement_detail(site, order, version):
        item = service.settlement(site, order, version)
        if not item:
            abort(404)
        return render_template("settlement.html", item=item)

    @app.get("/exports")
    def exports():
        return render_template("exports.html", period=request.args.get("period", "2026-11"))

    def download(data):
        return send_file(BytesIO(data), as_attachment=True, download_name="accepted_actual.v1.json",
                         mimetype="application/json", max_age=0)

    @app.get("/exports/current")
    def current_file():
        period = request.args.get("period", "")
        try:
            return download(service.export_current(period))
        except ReconciliationError as error:
            return render_template("exports.html", period=period, error=str(error)), 400

    @app.get("/orders/<site>/<order>/settlements/<int:version>/file")
    def settlement_file(site, order, version):
        try:
            return download(service.export_settlement(site, order, version))
        except ReconciliationError:
            abort(404)

    return app
