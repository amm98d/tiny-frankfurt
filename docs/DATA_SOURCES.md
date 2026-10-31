# Data sources (Hessen open geodata, HVBG)

Verified 2026-10-31. No login, no captcha, free.

## Download API (unofficial, used by gds.hessen.de downloadcenter)
- List folder: `GET https://gds.hessen.de/INTERSHOP/rest/WFS/HLBG-Geodaten-Site/-/downloadcenter?path=<folder>&page=N`
  → JSON `searchresult`, 20 entries/page, each with `fileSize`, `creationDate`, `downloadLink.uri`.
- File: `https://gds.hessen.de` + `downloadLink.uri` = `/downloadcenter/<YYYYMMDD>/<folder>/<file>.zip`.
- **`<YYYYMMDD>` = today.** Old dates give 404 → always list fresh, never store URLs.
- HEAD gives 405. GET with `Range:` works (206) → can read single members out of big ZIPs.

## LoD2 buildings (CityGML 1.0, AdV profile)
- Folder: `3D-Daten/3D-Gebäudemodelle/3D-Gebäudemodelle LoD2/Kreisfreie Stadt Frankfurt`
- 59 ZIPs, one per city part (`Frankfurt Bezirk N-LoD2.zip`, `Main-LoD2.zip`), 1–26 MB each. One `.gml` + `.txt` inside.
- CRS: EPSG:25832, heights DHHN2016 (EPSG:7837). GML is ~10× the ZIP size.
- Not tiled: a ZIP's coverage is only known from its GML `boundedBy` envelope.
- Pilot bbox needs: Bezirk 1, 30, 31, 32, 33, Main (Bezirk 9 and 14 just miss).

## DOP20 orthophotos
- Folder: `Luftbildinformationen/Digitale Orthophotos DOP20/Kreisfreie Stadt Frankfurt am Main`
- One ZIP `Frankfurt am Main - DOP20.zip`, 880 MB, 310 tiles of 1×1 km.
- Tile: `dop20_32_<xkm>_<ykm>_1_he.jpg` + `.jgw`. RGB JPEG, 0.2 m/px, ~3 MB. `.jgw` origin = pixel centre.
- Pilot: x 476–478 × y 5550–5551 → 6 tiles.
- Alternative: WCS `https://inspire-hessen.de/raster/dop20/ows` coverage `he_dop20` (any bbox).

## DGM1 terrain (not used in v1)
- Folder: `3D-Daten/Digitales Geländemodell (DGM1)/Kreisfreie Stadt Frankfurt am Main`, one 600 MB ZIP,
  1 km GeoTIFF tiles `DGM1_32_<x>_<y>_1_he.tif`.

## Helpers
- `Shape-Kachelname_1x1km.zip` (1 km tile index) and product PDFs in the "Dokumente …" folders.

## License
- §18 HVGG (since 30.09.2021): any use allowed, no conditions
  ([Nutzungsbedingungen](https://gds.hessen.de/INTERSHOP/web/WFS/HLBG-Geodaten-Site/de_DE/-/EUR/ViewTemplate-View?Template=content%2Fmain_agb&SelectedMenuItem=Nutzungsbedingungen)).
  Catalogue names it DL-DE/Zero-2.0 (unverified). Fine for a public repo.
- Credit anyway: "Geobasisdaten © Hessische Verwaltung für Bodenmanagement und Geoinformation (HVBG)".
