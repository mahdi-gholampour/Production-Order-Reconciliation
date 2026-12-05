# Verification evidence

The screenshots were captured from the independently executed synthetic demo at commit `fcbd1f1f2f9b39632df8a8e20ee19e7ca752754c`, using Chromium 158.0.8127.0. Desktop ran at 1440 × 900 and mobile at 390 × 844. The images are cropped to the settlement panels. The review names and records are fixtures.

## Desktop settlement after late MES evidence

Order A's accepted v2 records 995.000 kg of good output, 33.000 kg of scrap and 1052.000 kg of material consumed. The original v1 export remained byte-identical after reapproval.

![Desktop screenshot of order A accepted at v2](desktop-settlement.webp)

## Mobile settlement after a correction

Order B was initially withheld. After reviewing the corrective MES receipt, the accepted output records 993.000 kg of good output, 25.000 kg of scrap and 1055.000 kg of material consumed.

![Mobile screenshot of order B accepted after correction](mobile-correction.webp)

## Independent checks

The candidate passed all 86 tests and the independent X2 matrix. Using the original audit CSV, the line-20 corrective receipt returned HTTP 409 with no change to the case, history, generation or exports. The line-10 receipt resolved the case and was the only corrective evidence recorded. The browser and CLI exports matched on desktop and mobile.

See [local reproduction and the wider acceptance matrix](verification.md) and [the source and export contracts](contracts.md).
