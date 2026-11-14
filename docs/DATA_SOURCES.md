# Data sources (Hessen open geodata, HVBG + Frankfurt open data)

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

## Trees: Baumkataster Frankfurt (Stadt Frankfurt, Grünflächenamt) — T32, verified 2026-11-01
- Portal: https://offenedaten.frankfurt.de/#app/dcat/1819 ("Baumkataster OP", modified 06.02.2025).
  Metadata JSON: `GET https://offenedaten.frankfurt.de/service/app/dcat?id=1819&locale=de`.
- Download (stable, no date in URL): `https://offenedaten.frankfurt.de/dcat/dataset/de-he-frankfurtam-baumkataster_op/content.csv`
- One CSV, whole city, 17 MB, 163,569 trees. UTF-8, `;` separated, decimal comma.
- Columns: `Objelt ID` (sic), Baumnummer, `ETRS 89 Hochwert`, `ETRS 89 Rechtswert`, Lateinischer Name (species),
  `Kronen Durchmesser in Meter`, Stamm Umfang in cm, Strasse, `Baumhöhe` (m), Stamm Durchmesser, Pflanzjahr.
- CRS: ETRS89 / UTM 32N = EPSG:25832 (easting without zone prefix) — same as our grid.
- Content: public trees only (streets, parks, playgrounds, cemeteries). No private / courtyard trees →
  optional DOP20 canopy blobs (config `trees.canopy`). A few coordinate typos (e.g. y = 55556033) → dropped by bbox.
  Pilot area: 6,857 trees; crown and height filled for all (crown 2–30 m, height 0–39 m).
- Other services (not used): WMS `https://geowebdienste.frankfurt.de/Baumkataster` (no WFS),
  Esri mirror (ArcGIS item 8c50110f190e43599baf50701aaff13a).
- Old CKAN URLs (`www.offenedaten.frankfurt.de/dataset/...`) are dead since the portal moved.
- License: **Datenlizenz Deutschland – Namensnennung 2.0** (dl-de/by-2.0). Free, attribution required:
  "Baumkataster: Stadt Frankfurt am Main, Grünflächenamt (dl-de/by-2.0)".

## OpenStreetMap (ground, T36) — verified 2026-11-01
- Overpass API `https://overpass-api.de/api/interpreter` (mirror `overpass.private.coffee` as fallback), POST, no sign-up.
  Query in config `osm.query` (roads, railways, landuse/leisure/natural areas, parking, squares, water, piers, crossing nodes).
- 01 sends **one** query per fetch area (squares' scene extents + 50 m), caches raw JSON in `data/raw/osm/`
  (`index.json` = file -> bbox). Pilot: 11,897 elements, 7.5 MB. First try got 504 (busy) → retry/mirror.
- T39: third query `osm.street_query` (prefix `street`): lamps, benches, bins, bollards, bike parking, stops/shelters, cafes, ad columns, piers. Pilot: 3,712 elements, 1.1 MB.
- Alternative for big areas: Geofabrik `hessen-latest.osm.pbf` (no sign-up) — not needed yet.
- License: **ODbL 1.0**. Credit "© OpenStreetMap contributors" (in the viewer credits). Derived tiles = "produced work":
  credit is enough; the raw OSM data stays local (not in git).
- Gotchas: Main riverbank = `natural=water` multipolygon (relation 3893485); German signal crossings are mostly
  `crossing:markings=dashes` (drawn as zebra for the look, config `osm_ground.markings.zebra`).

## History (#23, checked 2026-11-13)
- **LfDH Hessen Baudenkmal** (listed monuments): WFS `https://geodienste.denkx.de/geoserver/denkx/wfs`, layer
  `denkx:baudenkmal`, GeoJSON in EPSG:25832, polygons + German description (`legalFoundationDocument`) + DenkXweb link.
  License **dl-de/by-2.0**, attribution "Landesamt für Denkmalpflege Hessen" (geoportal.hessen.de metadata). Centre: 1579 features, one paged request.
- **Wikidata** (CC0): SPARQL bbox (inception / opening) + entity claims for the poi.json landmarks.
- **OSM** building tags (start_date etc., ODbL): reused from the cached `buildings_*` file, no new query.
- **OSM Stadtteil boundaries** (admin_level 10, ODbL) + Europaviertel site relation 20230134: one Overpass query each, cached in `data/raw/history/` (estimated years, docs/HISTORY_AUDIT.md).
- **HVBG LoD2** roof type + measured height per building (same files as the map), cached as `data/raw/history/lod2_attrs_*.npy`.
- Credit: about page "Credits & licences" (config `pages`) + `history.credits` in history.json. Landmark facts checked against Wikipedia (no text copied): `docs/HISTORY_AUDIT.md`.

## License
- §18 HVGG (since 30.09.2021): any use allowed, no conditions
  ([Nutzungsbedingungen](https://gds.hessen.de/INTERSHOP/web/WFS/HLBG-Geodaten-Site/de_DE/-/EUR/ViewTemplate-View?Template=content%2Fmain_agb&SelectedMenuItem=Nutzungsbedingungen)).
  Catalogue names it DL-DE/Zero-2.0 (unverified). Fine for a public repo.
- Credit anyway: "Geobasisdaten © Hessische Verwaltung für Bodenmanagement und Geoinformation (HVBG)".

## Google Photorealistic 3D Tiles attribution (#6, checked 2026-11-02)
- [Map Tiles API policies](https://developers.google.com/maps/documentation/tile/policies): show the tiles' data attribution (glTF `asset.copyright`; all our cached tiles say `Google`) in one line on the map, plus "Google Maps" (logo, or text if space is short), and say which part of a hybrid scene is Google's.
- Ours: credits line `Map data ©2026 Google (Google Maps 3D Tiles: colours)` (config `viewer.credits`) + about page.
