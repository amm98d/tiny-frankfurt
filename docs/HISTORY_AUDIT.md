# History audit (#23 v2, 2026-11-13)

Rule (owner): the slider and any era colour use the year the **standing** building dates from. Burnt out / destroyed
and rebuilt (only a shell or nothing left) -> slider year = end of the rebuild, card says "originally X · rebuilt Y".
Damaged and repaired (roof, interior) -> original year, card says "restored". Values live in `config/project.yaml`
`history.landmarks` / `fixes` / `areas`; only checked landmarks get a card block.

Sources: every landmark checked against German + English Wikipedia and/or Wikidata (full article text via the APIs).
Old-town buildings: LfDH Hessen monument texts (DenkXweb, via the WFS) + German Wikipedia.

## What was wrong in phase 1
- Rebuilds were ignored: Römer 1405, Paulskirche 1833, Goethe-Haus 1755, Alte Oper 1880, Hauptwache 1730 were the
  **original** years, so they showed as standing through 1944. Now 1955 / 1948 / 1951 / 1981 / 1968.
- OSM `start_date` in the old town = first-built year of houses that burnt in 1944 (Haus zum Römer 1322, Salzhaus 1600,
  Steinernes Haus 1460, Leinwandhaus 1399, Dominikanerkloster 1245 ...). Fixed by hand (table below).
- The LfDH text parser took the first year in the text and skipped war years: "Rekonstruktion von 1946-51 des ... 1944
  zerstörten Originals von 1755" gave 1749. Now rebuild sentences are read (`parse_lfdh`): 21 texts in the centre are
  rebuilds (year = rebuild), 13 are only repairs (year kept). Checked by hand against all 74 texts that mention a rebuild.
- An archaeological monument (Bendergasse 1, "remains of the 2nd-16th c.") dated the new Neue Altstadt houses 1550.
  Archaeology texts are skipped now; the Neue Altstadt (2012-18) is an area rule for undated houses (39 buildings).
- Wikidata `inception` is often the **institution** (Städel 1816, Goethe-Haus 1859, MMK 1981, Historisches Museum
  1878), not the building. Not used for cards any more.
- Wrong / weak QIDs in poi.json (facts taken from the right articles): European Central Bank (Q126362911 = "Skytower"),
  Museum Angewandte Kunst (Q28738558 = its library), Börse and Nextower (no Wikipedia links).
- Phase-1 notes with errors: Eiserner Steg "iron footbridge of 1869" (today's bridge is the 1912 design, rebuilt 1946);
  Hauptwache "rebuilt 1968" without the 1954 rebuild; Liebfrauenkirche "14th-15th c." (finished by about 1321).

## Landmarks (57)
| Landmark | Slider year | Originally | Rebuilt / restored | Phase 1 | Sources | Notes |
|---|---|---|---|---|---|---|
| Römer | 1955 | 1405 | 1951-55 after the 1944 fire | 1405 | [1](https://de.wikipedia.org/wiki/R%C3%B6mer_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/R%C3%B6mer) [3](https://www.wikidata.org/wiki/Q195146) | de-wiki: rebuild approved May 1951, works essentially done 1952, formal reopening 1955 (en-wiki: re-inaugurated 1955). 4 of 11 sub-buildings are 1950s new build |
| Dom | 1514 |  | restored 1948-53 | 1260 | [1](https://de.wikipedia.org/wiki/Kaiserdom_St._Bartholom%C3%A4us) [2](https://en.wikipedia.org/wiki/Frankfurt_Cathedral) [3](https://www.wikidata.org/wiki/Q57341) | Wikidata inception 1239 = start of Gothic rebuild; de-wiki: built essentially 1250-1514; tower completed only 1877 after 1867 fire. de: post-war rebuild began 1 |
| Paulskirche | 1948 | 1833 | 1947-48 after the 1944 fire | 1833 | [1](https://de.wikipedia.org/wiki/Paulskirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/St._Paul%27s_Church%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q198106) | Wikidata 'dissolved 1944' refers to church use. Rebuild: foundation stone 17 Mar 1947, reopened 18 May 1948 (de). |
| Eiserner Steg | 1946 | 1868 | 1946 (blown up 1945) | 1869 | [1](https://de.wikipedia.org/wiki/Eiserner_Steg_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Eiserner_Steg) [3](https://www.wikidata.org/wiki/Q1313525) | First bridge built 1868 but inaugurated Sept 1869 (de). Current structure = 1912 design; blown up by Wehrmacht 1945, rebuilt 'unchanged' 1946; raised again 1993 |
| Alte Brücke | 1926 |  | middle span 1965 | - | [1](https://de.wikipedia.org/wiki/Alte_Br%C3%BCcke_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Alte_Br%C3%BCcke_%28Frankfurt%29) [3](https://www.wikidata.org/wiki/Q435406) | 1222 = first documented mention, not build year (bridge may be older). Old bridge demolished 1914; new one inaugurated 15 Aug 1926. Middle steel truss in servic |
| Main Tower | 1999 |  |  | 1999 | [1](https://de.wikipedia.org/wiki/Main_Tower) [2](https://en.wikipedia.org/wiki/Main_Tower) [3](https://www.wikidata.org/wiki/Q321291) | Completed 1999 (first tenants Nov 1999); inaugurated 28 Jan 2000 (Wikidata opening 2000). |
| Commerzbank Tower | 1997 |  |  | 1997 | [1](https://de.wikipedia.org/wiki/Commerzbank_Tower) [2](https://en.wikipedia.org/wiki/Commerzbank_Tower) [3](https://www.wikidata.org/wiki/Q151765) | de: topping-out 1996; en: construction 1994, took three years. |
| Städel | 1963 | 1878 | by 1963 after war damage | 1878 | [1](https://de.wikipedia.org/wiki/St%C3%A4delsches_Kunstinstitut) [2](https://en.wikipedia.org/wiki/St%C3%A4del) [3](https://www.wikidata.org/wiki/Q163804) | Rebuild completion: de 1963 vs en 1966 (Johannes Krahn). Institute founded 1816 (Wikidata inception) = foundation, not this building. Extensions 1990 and 2012. |
| Hauptbahnhof | 1888 |  |  | 1888 | [1](https://de.wikipedia.org/wiki/Frankfurt_%28Main%29_Hauptbahnhof) [2](https://en.wikipedia.org/wiki/Frankfurt_%28Main%29_Hauptbahnhof) [3](https://www.wikidata.org/wiki/Q165368) | Bombed heavily (11 Dec 1944); neither wiki gives a dated post-war repair of the halls. Outer halls added 1924. |
| Alte Oper | 1981 | 1880 | 1976-81 as a concert hall | 1880 | [1](https://de.wikipedia.org/wiki/Alte_Oper) [2](https://en.wikipedia.org/wiki/Alte_Oper) [3](https://www.wikidata.org/wiki/Q436079) | Built 1873-1880; destroyed 1944; reopened 28 Aug 1981. Interior entirely new; facade reconstructed on the ruin. |
| European Central Bank | 2014 |  |  | 2014 | [1](https://www.wikidata.org/wiki/Q126362911) [2](https://de.wikipedia.org/wiki/Sitz_der_Europ%C3%A4ischen_Zentralbank) [3](https://en.wikipedia.org/wiki/Seat_of_the_European_Central_Bank) [4](https://de.wikipedia.org/wiki/Gro%C3%9Fmarkthalle_%28Frankfurt_am_Main%29) | Given QID Q126362911 is 'Skytower' with no wiki links; facts from de 'Sitz der EZB' / en 'Seat of the ECB'. Completed 2014, official opening 18 Mar 2015. Grossm |
| Hauptwache | 1968 | 1730 | 1954, re-erected 1968 | 1730 | [1](https://de.wikipedia.org/wiki/Hauptwache_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Hauptwache_%28Frankfurt_am_Main%29) [3](https://www.wikidata.org/wiki/Q195116) | de: simplified rebuild to 1954, dismantled 1967, faithfully rebuilt 1968. Neither source says how much original stone was reused. |
| Historisches Museum | 2017 |  |  | 2017 | [1](https://de.wikipedia.org/wiki/Historisches_Museum_Frankfurt) [2](https://en.wikipedia.org/wiki/Historical_Museum%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q198347) | 1972 concrete building demolished 2011; new building opened 7 Oct 2017; historic Saalhof parts reopened 26 May 2012. Wikidata inception 1878 = founding. |
| Schirn | 1986 |  |  | 1986 | [1](https://de.wikipedia.org/wiki/Schirn_Kunsthalle_Frankfurt) [2](https://en.wikipedia.org/wiki/Schirn_Kunsthalle_Frankfurt) [3](https://www.wikidata.org/wiki/Q176293) | Construction from 1983, opened 1986. |
| Alte Nikolaikirche | 1290 (approx) |  | roof rebuilt 1947-48 | 1264 | [1](https://de.wikipedia.org/wiki/Alte_Nikolaikirche) [2](https://en.wikipedia.org/wiki/Old_St._Nicholas_Church) [3](https://www.wikidata.org/wiki/Q436054) | Wikidata inception 1467 = major remodel (roof gallery); de-wiki: new nave completed 1290, chapel predecessor c.1200. |
| Kleinmarkthalle | 1954 |  |  | 1954 | [1](https://de.wikipedia.org/wiki/Kleinmarkthalle_Frankfurt) [2](https://www.wikidata.org/wiki/Q1746954) | No en-wiki article. Old hall stood at a different site. Wikidata: inception 1954, topping-out 1953. |
| Goethe-Haus | 1951 | 1756 | 1947-51 reconstruction | 1755 | [1](https://de.wikipedia.org/wiki/Goethe-Haus) [2](https://en.wikipedia.org/wiki/Goethe_House) [3](https://www.wikidata.org/wiki/Q896039) | Wikidata inception 1859 (museum opening) is wrong for the building. en: first house c.1618; de: two houses bought 1733, rebuilt as one 1755/56. Goethe was born  |
| Holbeinsteg | 1990 |  |  | - | [1](https://de.wikipedia.org/wiki/Holbeinsteg) [2](https://www.wikidata.org/wiki/Q1624281) | Only de-wiki article; Wikidata has no date. |
| Liebieghaus | 1896 |  |  | 1896 | [1](https://de.wikipedia.org/wiki/Liebieghaus_Skulpturensammlung) [2](https://en.wikipedia.org/wiki/Liebieghaus) [3](https://www.wikidata.org/wiki/Q1823966) | No WWII damage mentioned in de/en. Gallery wing 1909, extension 1990, renovation 2009. Wikidata 1909 = museum opening. |
| Museum Angewandte Kunst | 1985 |  |  | 1987 | [1](https://www.wikidata.org/wiki/Q28738558) [2](https://de.wikipedia.org/wiki/Museum_Angewandte_Kunst_%28Frankfurt_am_Main%29) [3](https://en.wikipedia.org/wiki/Museum_Angewandte_Kunst) | Given QID Q28738558 is the museum's library, not the museum. Facts from de/en 'Museum Angewandte Kunst'. Opened 25 Apr 1985. |
| Museum für Kommunikation | 1990 |  |  | 1955 | [1](https://de.wikipedia.org/wiki/Museum_f%C3%BCr_Kommunikation_Frankfurt) [2](https://en.wikipedia.org/wiki/Museum_of_Communication_Frankfurt) [3](https://www.wikidata.org/wiki/Q1954640) | Wikidata inception 1955/opening 1958 = institution. Villa de Neufville (1891-93) houses admin. |
| Architekturmuseum | 1984 |  |  | 1912 | [1](https://de.wikipedia.org/wiki/Deutsches_Architekturmuseum) [2](https://en.wikipedia.org/wiki/Deutsches_Architekturmuseum) [3](https://www.wikidata.org/wiki/Q885179) | Gutted and rebuilt inside 1979-1984; renovated 2001. |
| Jüdisches Museum | 1820 |  |  | 1988 | [1](https://de.wikipedia.org/wiki/J%C3%BCdisches_Museum_Frankfurt) [2](https://en.wikipedia.org/wiki/Jewish_Museum_Frankfurt) [3](https://www.wikidata.org/wiki/Q278571) | Untermainkai 15 built 1820 (J. F. C. Hess); museum opened 9 Nov 1988; renovated + new building, reopened 21 Oct 2020. War damage to the palais not documented in |
| Untermainbrücke | 1990 | 1874 | 1949 and again 1989-90 | - | [1](https://de.wikipedia.org/wiki/Untermainbr%C3%BCcke) [2](https://www.wikidata.org/wiki/Q1257217) | Only de-wiki. 1989-90 total renovation took the bridge down to its piers and rebuilt it. |
| Dreikönigskirche | 1880 |  |  | 1875 | [1](https://de.wikipedia.org/wiki/Dreik%C3%B6nigskirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Dreik%C3%B6nigskirche%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q1185719) | Consecrated May 1881; en says completed 1880. |
| Eschenheimer Turm | 1428 |  |  | 1428 | [1](https://de.wikipedia.org/wiki/Eschenheimer_Turm) [2](https://en.wikipedia.org/wiki/Eschenheimer_Turm) [3](https://www.wikidata.org/wiki/Q883643) | No WWII damage mentioned. First gate at site 1346. |
| Börse | 1879 |  |  | 1874 | [1](https://www.wikidata.org/wiki/Q116515155) [2](https://de.wikipedia.org/wiki/Deutsche_B%C3%B6rse_Frankfurt) [3](https://en.wikipedia.org/wiki/Frankfurt_Stock_Exchange) | Given QID has no wiki links; used de 'Deutsche Börse Frankfurt' and en 'Frankfurt Stock Exchange'. Repair date of the building not found. |
| Silberturm | 1978 |  |  | 1978 | [1](https://de.wikipedia.org/wiki/Silberturm) [2](https://en.wikipedia.org/wiki/Silberturm) [3](https://www.wikidata.org/wiki/Q247531) | Fire on 32nd floor 1998. |
| Messeturm | 1990 |  |  | 1991 | [1](https://de.wikipedia.org/wiki/Messeturm_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Messeturm) [3](https://www.wikidata.org/wiki/Q156198) | Construction from July 1988; first floors occupied Oct 1990. |
| Westend Tower | 1993 |  |  | 1993 | [1](https://de.wikipedia.org/wiki/Westendstra%C3%9Fe_1) [2](https://en.wikipedia.org/wiki/Westendstrasse_1) [3](https://www.wikidata.org/wiki/Q657979) |  |
| Tower 185 | 2011 |  |  | 2011 | [1](https://de.wikipedia.org/wiki/Tower_185) [2](https://en.wikipedia.org/wiki/Tower_185) [3](https://www.wikidata.org/wiki/Q708060) | de: construction Aug 2008-Dec 2011, but also 'office tower completed and occupied early 2012'. |
| Omniturm | 2019 |  |  | - | [1](https://de.wikipedia.org/wiki/Omniturm) [2](https://en.wikipedia.org/wiki/Omniturm) [3](https://www.wikidata.org/wiki/Q15107362) | Wikidata has no date. |
| ONE | 2022 |  |  | - | [1](https://de.wikipedia.org/wiki/One_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/One_%28Frankfurt%29) [3](https://www.wikidata.org/wiki/Q42000797) | Completion was planned 2021; finished June 2022. |
| Trianon | 1993 |  |  | 1993 | [1](https://de.wikipedia.org/wiki/Trianon_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Trianon_%28Frankfurt_am_Main%29) [3](https://www.wikidata.org/wiki/Q195166) |  |
| Grand Tower | 2020 |  |  | - | [1](https://de.wikipedia.org/wiki/Grand_Tower_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Grand_Tower_%28Frankfurt_am_Main%29) [3](https://www.wikidata.org/wiki/Q42000794) |  |
| OpernTurm | 2009 |  |  | 2009 | [1](https://de.wikipedia.org/wiki/Opernturm) [2](https://en.wikipedia.org/wiki/Opernturm) [3](https://www.wikidata.org/wiki/Q686644) | de gives topping-out Feb 2009, first tenant Nov 2009; en says completed late 2009. |
| TaunusTurm | 2014 |  |  | 2014 | [1](https://de.wikipedia.org/wiki/Taunusturm) [2](https://en.wikipedia.org/wiki/Taunusturm) [3](https://www.wikidata.org/wiki/Q830533) |  |
| English Theatre Frankfurt | 2003 |  |  | 1979 | [1](https://de.wikipedia.org/wiki/The_English_Theatre_Frankfurt) [2](https://en.wikipedia.org/wiki/The_English_Theatre_Frankfurt) [3](https://www.wikidata.org/wiki/Q2411083) [4](https://de.wikipedia.org/wiki/Gallileo) | Theatre founded 1979 (Wikidata), moved into Gallileo 2003. Gallileo: de 2000-2003, en 1999-2003. Temporarily in Theater im Zoo from 2024 during refurbishment. |
| WestendGate | 1976 |  |  | 1976 | [1](https://de.wikipedia.org/wiki/Westend_Gate) [2](https://en.wikipedia.org/wiki/Westend_Gate) [3](https://www.wikidata.org/wiki/Q686587) |  |
| Marienturm | 2019 |  |  | 2019 | [1](https://de.wikipedia.org/wiki/Marienturm_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Marienturm) [3](https://www.wikidata.org/wiki/Q1738921) | Given QID's label is 'Marieninsel'; its wiki links point to the tower. |
| Skyper | 2004 |  |  | 2004 | [1](https://de.wikipedia.org/wiki/Skyper_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Skyper) [3](https://www.wikidata.org/wiki/Q166893) | Wikidata opening 2005 (handover). Ensemble 2002-04. |
| Eurotower | 1977 |  |  | 1977 | [1](https://de.wikipedia.org/wiki/Eurotower) [2](https://en.wikipedia.org/wiki/Eurotower_%28Frankfurt_am_Main%29) [3](https://www.wikidata.org/wiki/Q198046) | Wikidata opening 1978. |
| One Forty West | 2020 |  |  | 2020 | [1](https://de.wikipedia.org/wiki/One_Forty_West) [2](https://en.wikipedia.org/wiki/One_Forty_West) [3](https://www.wikidata.org/wiki/Q42000799) | de: construction start end 2016; en: 2017-2020; hotel opened 2021. |
| City Haus I | 1974 |  |  | 1974 | [1](https://de.wikipedia.org/wiki/City-Haus_I) [2](https://en.wikipedia.org/wiki/City-Haus) [3](https://www.wikidata.org/wiki/Q195138) |  |
| FBC Hochhaus | 1981 |  |  | 1981 | [1](https://de.wikipedia.org/wiki/Frankfurter_B%C3%BCro_Center) [2](https://en.wikipedia.org/wiki/Frankfurter_B%C3%BCro_Center) [3](https://www.wikidata.org/wiki/Q555113) |  |
| Katharinenkirche | 1954 | 1681 | 1950-54 after the 1944 fire | 1681 | [1](https://de.wikipedia.org/wiki/Katharinenkirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/St._Catherine%27s_Church%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q195176) | Wikidata 1681 matches. |
| Henninger Turm | 2017 |  |  | 2017 | [1](https://de.wikipedia.org/wiki/Neuer_Henninger-Turm) [2](https://www.wikidata.org/wiki/Q59149414) [3](https://de.wikipedia.org/wiki/Henninger-Turm) [4](https://en.wikipedia.org/wiki/Henninger_Turm) | Given QID = Neuer Henninger-Turm (no en article). Completion: de Nov 2017 (restaurant 2018), en summer 2017. Old tower 1959-61, demolished 2013. |
| Pollux | 1997 |  |  | 1997 | [1](https://de.wikipedia.org/wiki/Kastor_und_Pollux_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Kastor_und_Pollux) [3](https://www.wikidata.org/wiki/Q471326) | Wikidata opening 1999. |
| Nextower | 2011 |  |  | - | [1](https://www.wikidata.org/wiki/Q20962714) [2](https://de.wikipedia.org/wiki/Palaisquartier) | Given QID has no wiki links; data from de 'Palaisquartier' (intro says complex 2004-2010, body says towers completed and occupied in 2011). |
| The Spin | 2023 |  |  | - | [1](https://de.wikipedia.org/wiki/The_Spin) [2](https://en.wikipedia.org/wiki/The_Spin_%28Frankfurt%29) [3](https://www.wikidata.org/wiki/Q42172924) |  |
| Deutschordenskirche | 1965 | 1309 | 1963-65 after war damage | 1709 | [1](https://de.wikipedia.org/wiki/Deutschordenskirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Deutschordenskirche_%28Frankfurt_am_Main%29) [3](https://www.wikidata.org/wiki/Q1206439) | de: church heavily damaged, order house burnt out 4 Oct 1943; rebuild 1963, reconsecrated 16 May 1965. |
| Garden Tower | 1976 |  |  | 1976 | [1](https://de.wikipedia.org/wiki/Garden_Tower) [2](https://en.wikipedia.org/wiki/Garden_Tower) [3](https://www.wikidata.org/wiki/Q471336) |  |
| Liebfrauenkirche | 1956 | 1321 | 1955-56 after the 1944 fire | 1344 | [1](https://de.wikipedia.org/wiki/Liebfrauenkirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/Liebfrauen%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q1423050) | Wikidata inception 1301; de: completed 'at latest 1321'. Bells 1954. |
| Nebbiensches Gartenhaus | 1810 |  |  | 1810 | [1](https://de.wikipedia.org/wiki/Nebbiensches_Gartenhaus) [2](https://www.wikidata.org/wiki/Q1973187) | Only de-wiki. Wings added after 1840; renovated 1952. |
| Museum MMK | 1991 |  |  | 1987 | [1](https://de.wikipedia.org/wiki/Museum_f%C3%BCr_Moderne_Kunst) [2](https://en.wikipedia.org/wiki/Museum_f%C3%BCr_Moderne_Kunst) [3](https://www.wikidata.org/wiki/Q456994) | Wikidata inception 1981 = museum founding. |
| Kirche St. Leonhard | 1219 |  |  | 1219 | [1](https://de.wikipedia.org/wiki/Leonhardskirche_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/St._Leonhard%2C_Frankfurt) [3](https://www.wikidata.org/wiki/Q1151086) | Only parts of the west gable collapsed in 1944. |
| Deutsches Filminstitut Filmmuseum | 1984 |  |  | - | [1](https://de.wikipedia.org/wiki/Deutsches_Filmmuseum) [2](https://www.wikidata.org/wiki/Q1205629) | Only de-wiki; villa construction year not given (DenkXweb 'Schaumainkai 41' would have it). |

## Old town: single buildings fixed by hand (`history.fixes`)
| Building | Slider year | Originally | Rebuilt | Source |
|---|---|---|---|---|
| Haus zum Römer | 1955 | 1405 | 1951-55 after the 1944 fire | see below |
| Haus zum Goldenen Schwan | 1955 |  | 1951-55 after the 1944 fire | see below |
| Haus Löwenstein | 1955 |  | 1951-55 after the 1944 fire | see below |
| Haus Frauenstein | 1955 |  | 1951-55 after the 1944 fire | see below |
| Salzhaus | 1955 |  | 1951-55 after the 1944 fire (new facade) | see below |
| Haus Wanebach | 1955 |  | 1951-55 after the 1944 fire | see below |
| Alt-Limpurg / Laderam | 1955 |  | 1951-55 after the 1944 fire | see below |
| Haus Silberberg | 1955 |  | 1951-55 after the 1944 fire | see below |
| Großer Engel | 1984 | 1562 | 1981-84 reconstruction (Ostzeile) | see below |
| Goldener Greif | 1984 |  | 1981-84 reconstruction (Ostzeile) | see below |
| Wilder Mann | 1984 |  | 1981-84 reconstruction (Ostzeile) | see below |
| Kleiner Dachsberg | 1984 |  | 1981-84 reconstruction (Ostzeile) | see below |
| Großer Laubenberg | 1984 |  | 1981-84 reconstruction (Ostzeile) | see below |
| Kleiner Laubenberg | 1984 |  | 1981-84 reconstruction (Ostzeile) | see below |
| Schwarzer Stern | 1984 | 1610 | 1981-84 reconstruction | see below |
| Steinernes Haus | 1962 | 1464 | 1959-62 reconstruction | see below |
| Leinwandhaus | 1984 | 1399 | reconstructed, reopened 1984 | see below |
| Burnitzbau | 1953 (approx) | 1842 | early 1950s | see below |
| Bernusbau | 1953 (approx) | 1717 | early 1950s | see below |
| Dominikanerkloster | 1957 | 1245 | 1955-57 after total destruction 1944 | see below |
| LfDH Karmelitergasse 3 | 1957 | 1246 | north wing + cloister 1955-57 | see below |
| Saalhof | 1953 (approx) | 1160 | early 1950s after the 1944 fire, restored 2012 | see below |
| Zollhaus | 1840 |  |  | see below |
| LfDH Fahrtor 2 | 1840 |  |  | see below |
| LfDH St. Bartholomäus Dom | 1514 |  | restored 1948-53 | see below |
| LfDH Fahrgasse 27 | 1938 |  |  | see below |
| LfDH Weckmarkt 17 | 1984 | 1399 | reconstructed, reopened 1984 | see below |
| LfDH Saalgasse 2 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 6 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 8 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 10 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 12 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 14 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 16 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 18 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 22 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 24 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 26 | 1986 (approx) |  |  | see below |
| LfDH Saalgasse 28 | 1986 (approx) |  |  | see below |

Sources for the old-town rows:
- **Römerberg Ostzeile**: originally 15th-17th c. (e.g. Schwarzer Stern 1610, Großer Engel 1562, Großer Laubenberg before 1500); Burnt down to stone ground floors on 22 Mar 1944; 1950s infill demolished c.1969-70 for U-Bahn; rebuilt 1981-1984 (sources vary: 1981-83 / 1982-84). [1](https://de.wikipedia.org/wiki/R%C3%B6merberg_%28Frankfurt_am_Main%29) [2](https://de.wikipedia.org/wiki/Gro%C3%9Fer_und_Kleiner_Engel) [3](https://de.wikipedia.org/wiki/Haus_Wertheim_%28Frankfurt_am_Main%29)
- **Haus Wertheim**: originally c. 1600; Survived 1944 essentially undamaged - only one of ~1250 old-town timber houses; rebuilt - (survived). [1](https://de.wikipedia.org/wiki/Haus_Wertheim_%28Frankfurt_am_Main%29) [2](https://de.wikipedia.org/wiki/Neue_Frankfurter_Altstadt)
- **Steinernes Haus**: originally 1464; Burnt out 22 Mar 1944, facade then brought down by a bomb; rebuilt 1959-1962 (fairly faithful reconstruction). [1](https://de.wikipedia.org/wiki/Steinernes_Haus_%28Frankfurt_am_Main%29)
- **Leinwandhaus**: originally 1396-1399; Destroyed 1944 (fire damage Dec 1943); ruin left until 1980s; rebuilt 1980s reconstruction, reopened March 1984. [1](https://de.wikipedia.org/wiki/Leinwandhaus_%28Frankfurt_am_Main%29)
- **Saalhof/Rententurm**: originally Saalhof 12th c. (chapel c. 1200, oldest surviving building); Rententurm 1454-1456; 1944: all Saalhof buildings except Fahrtor 6 destroyed; Rententurm partly burnt, roof lost; rebuilt Early 1950s (Rententurm, Bernusbau, Burnitzbau); restored ensemble opened 2012. [1](https://de.wikipedia.org/wiki/Saalhof) [2](https://de.wikipedia.org/wiki/Rententurm)
- **Karmeliterkloster**: originally Founded 1246; cloister/refectory 1460-1520 (Ratgeb murals 1513-23); Largely destroyed March 1944; rebuilt North wing + cloister 1955-1957; church rebuilt simplified in 1980s. [1](https://de.wikipedia.org/wiki/Karmeliterkloster_%28Frankfurt_am_Main%29)
- **Dominikanerkloster**: originally Founded 1233, buildings done 1245; church choir 1470; Totally destroyed in 1944 air raid; rebuilt Convent 1955-1957; church (Heiliggeistkirche) 1958-1961. [1](https://de.wikipedia.org/wiki/Dominikanerkloster_Frankfurt_am_Main)
- **Haus zum Esslinger**: originally Medieval core (exact date unclear); Burnt out March 1944; ruin blown up 1950; rebuilt Dom-Römer project 2012-2018 (creative reconstruction); Struwwelpeter museum opened Sept 2019. [1](https://de.wikipedia.org/wiki/Haus_zum_Esslinger) [2](https://de.wikipedia.org/wiki/Neue_Frankfurter_Altstadt)
- **Goldene Waage**: originally 1618-1619; Destroyed 22 Mar 1944; remains cleared 1950; rebuilt Dom-Römer project; exterior done Dec 2017, opened Dec 2019 (interior also reconstructed). [1](https://de.wikipedia.org/wiki/Haus_zur_Goldenen_Waage_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/New_Frankfurt_Old_Town)
- **Großer Engel**: originally 1562; Burnt down to stone ground floor 22 Mar 1944; rebuilt 1983-1984 with the Ostzeile (topping-out April 1983). [1](https://de.wikipedia.org/wiki/Gro%C3%9Fer_und_Kleiner_Engel) [2](https://de.wikipedia.org/wiki/R%C3%B6merberg_%28Frankfurt_am_Main%29)
- **Schwarzer Stern**: originally 1610; Only stone ground floor left after 1944; rebuilt 1981-1984 with the Ostzeile (faithful reconstruction). [1](https://de.wikipedia.org/wiki/R%C3%B6merberg_%28Frankfurt_am_Main%29) [2](https://en.wikipedia.org/wiki/New_Frankfurt_Old_Town)
- **Römer houses** (Zum Römer, Goldener Schwan, Löwenstein, Frauenstein, Salzhaus, Wanebach, Alt-Limpurg, Silberberg):
  burnt out 22 March 1944, rebuilt 1951-55 (de/en Wikipedia "Römer"). Salzhaus got a new facade.
- **Saalgasse houses** (Saalgasse 2-28): postmodern row built with the Schirn, 1983-86 (no exact year per house; marked
  approx 1986). [frankfurt.de](https://frankfurt.de/english/discover-and-experience/sightseeing/historical-buildings/saal-lane),
  LfDH texts (no year).
- **Zollhaus / Fahrtor 2**: customs house of 1840 (LfDH); before, the Saalhof polygon wrongly dated it 1160.
- **Fahrgasse 27**: house of 1938 with a relief of about 1750 over the door (LfDH); phase 1 had 1750.
- **Neue Altstadt** (area rule, undated houses only): Dom-Römer project, built 2012-18, opened Sept 2018
  ([Wikipedia](https://de.wikipedia.org/wiki/Neue_Frankfurter_Altstadt)). Goldene Waage: outside done Dec 2017, opened 2019.
- **Haus Wertheim** (Fahrtor 1): survived 1944, kept at about 1600.

## Kept as original (damaged and repaired, judgement)
Dom (1514, restored 1948-53; tower survived), Alte Nikolaikirche (about 1290, roof rebuilt 1947-48), Hauptbahnhof,
Börse, Dreikönigskirche (light damage), Mainkai 40 ("kaum zerstört"), Neues Rathaus north wing, Braubachstraße
1906-1914 houses, roof-only damage in LfDH texts. Alte Brücke = the 1926 bridge (middle span 1965).

## Limits
- 93 % of the centre's buildings have no documented year (no open building-age data for Frankfurt): they get an
  estimate (next section).
- Rebuilds outside the old town are only caught when the LfDH text says so; OSM years elsewhere may still be
  first-built years of rebuilt houses.
- Full list of every dated building with source: `out/qa/history/buildings_centre.tsv` (made by 19_history.py).

## Estimates for undated buildings (v3, 2026-11-14)
93 % of the centre's buildings have no documented year. They now get an **estimated** year so the city grows
plausibly on the slider; estimates are never shown as exact (much wider fade, no "just built" glow, the slider note says
"estimated"). Code: `estimate()` in `pipeline/19_history.py`, values: config `history.estimate`.

**How one building is estimated**
1. **Stadtteil**: the OSM Stadtteil boundary (admin_level 10, Overpass, cached `data/raw/history/stadtteile_osm.json`)
   its footprint lies in. Europaviertel = OSM site relation 20230134 (checked first).
2. **Kind** from the HVBG LoD2 model (same data the map is rendered from): measured height and roof type (ALKIS code).
   - **tall**: >= 100 m -> 1972-2020, >= 50 m -> 1960-2010 (Frankfurt high-rises: Zürich-Haus 68 m 1960, >= 100 m only
     from 1972; the Dom and the Henninger silo are the old exceptions and are dated anyway).
   - **flat** (roof code 1000, Flachdach): post-war modernism in this city -> the district's post-war era.
   - **pitched** (gable, hip, mansard ...): the district's main historic era.
   - **unknown** (no LoD2 match, mostly sheds): treated as pitched.
3. **Year** = start + f x (end - start) of that era, f = a fixed per-building number from its position (so every
   building gets the same year on every run, and a district grows over its era instead of popping at once).
4. **Plots** (Altstadt, Innenstadt only): today's buildings there are post-war (~90 % destroyed in 1943/44), but the
   plots were built up since the Middle Ages. They show as **pale** (paper wash over today's picture = "an earlier house
   stood here") from the plot era until March 1944, then gone until the post-war year. Dated rebuilt houses do the
   same with their real first year (Römer pale from 1405, gone 1944-1955).

**Eras used** (config `history.estimate.zones`; P = pitched, F = flat; plots in brackets)
| Stadtteil | P | F | Plots | Basis |
|---|---|---|---|---|
| Altstadt | 1950-65 | 1950-70 | 1150-1350 | Staufenmauer ~1180; nearly total destruction 1944; rebuilt 1950s-60s |
| Innenstadt | 1950-68 | 1950-72 | 1333-1700 | Neustadt 1333; ~90 % destroyed inside the ring; rebuilt to late 1960s |
| Bahnhofsviertel | 1889-1915 | 1950-75 | | laid out after the 1888 station |
| Westend Süd | 1850-1905 | 1955-80 | | villas from early 1800s, full ~1900; offices 1960s-70s |
| Westend Nord | 1900-30 | 1950-75 | | sparse until ~1900; IG Farben 1928-30 |
| Nordend West / Ost | 1870-1914 | 1950-70 | | Gründerzeit |
| Ostend | 1870-1914 | 1950-75 | | Gründerzeit, Osthafen 1908+ |
| Bornheim | 1875-1914 | 1950-75 | | village 1194, built up late 19th c. |
| Sachsenhausen Nord | 1870-1912 | 1950-70 | | Gründerzeit (+ medieval core, not separated) |
| Sachsenhausen Süd | 1920-60 | 1950-80 | | 1920s, 1950s, 1970s estates |
| Gallus | 1888-1914 | 1950-80 | | industry after 1888 |
| Europaviertel | 2005-20 | 2005-20 | | former freight yard |
| Gutleutviertel | 1870-1914 | 1950-90 | | late 19th c.; Westhafen 1993-2008 |
| Bockenheim | 1880-1914 | 1950-75 | | Gründerzeit after joining in 1895 |
| Niederrad | 1900-50 | 1962-80 | | Bürostadt 1962-70s |
| Oberrad | 1951-75 | 1951-75 | | ~90 % destroyed, rebuilt from 1951 |
| others | 1900-60 | 1950-80 | | default |

**Result on the slider** (checked in Edge + Firefox): 1300 = only the old town (pale medieval plots) + Dom, Leonhard,
Nikolaikirche, Saalhof chapel; 1600 = old town + Neustadt; 1900 = Gründerzeit districts standing, inner city pale;
1944 = inner city vanishes; 1950-1970 = post-war inner city and flat-roofed infill appear; 1972+ = towers.
Examples: a pitched house in Nordend West -> somewhere 1870-1914; a flat-roofed office in Westend Süd -> 1955-1980; a
70 m tower anywhere -> 1960-2010; an undated house by the Römer -> pale 1150-1350 until 1944, then 1950-1965.

**Limits (said honestly)**: an estimate is a district-level average, not this house's year. Gründerzeit districts were
also heavily bombed (parts > 70 %), so some pitched-roof houses there are post-war; flat roofs also exist on 1920s Ernst
May estates (Bornheimer Hang, Hellerhof) and are then dated too late. Alt-Sachsenhausen's medieval core is not
separated from Sachsenhausen Nord.

**Sources** (key quotes per Stadtteil: `docs/HISTORY_ERAS_NOTES.md`):
[Luftangriffe auf Frankfurt](https://de.wikipedia.org/wiki/Luftangriffe_auf_Frankfurt_am_Main),
[Geschichte der Stadt Frankfurt](https://de.wikipedia.org/wiki/Geschichte_der_Stadt_Frankfurt_am_Main),
[Altstadt de](https://de.wikipedia.org/wiki/Frankfurt-Altstadt) / [en](https://en.wikipedia.org/wiki/Altstadt_(Frankfurt_am_Main)),
[Innenstadt de](https://de.wikipedia.org/wiki/Frankfurt-Innenstadt) / [en](https://en.wikipedia.org/wiki/Innenstadt_(Frankfurt_am_Main)),
[Wallanlagen](https://de.wikipedia.org/wiki/Frankfurter_Wallanlagen),
[Bahnhofsviertel](https://en.wikipedia.org/wiki/Bahnhofsviertel),
[Westend](https://en.wikipedia.org/wiki/Westend_(Frankfurt_am_Main)), [Häuserkampf](https://de.wikipedia.org/wiki/Frankfurter_Häuserkampf),
[Nordend](https://en.wikipedia.org/wiki/Nordend_(Frankfurt_am_Main)), [Ostend](https://de.wikipedia.org/wiki/Frankfurt-Ostend),
[Bornheim](https://de.wikipedia.org/wiki/Frankfurt-Bornheim), [Sachsenhausen de](https://de.wikipedia.org/wiki/Frankfurt-Sachsenhausen) /
[en](https://en.wikipedia.org/wiki/Sachsenhausen_(Frankfurt_am_Main)), [Gallus](https://de.wikipedia.org/wiki/Frankfurt-Gallus),
[Hellerhofsiedlung](https://de.wikipedia.org/wiki/Hellerhofsiedlung), [Europaviertel](https://en.wikipedia.org/wiki/Europaviertel),
[Gutleutviertel](https://en.wikipedia.org/wiki/Gutleutviertel), [Bockenheim](https://en.wikipedia.org/wiki/Bockenheim_(Frankfurt_am_Main)),
[Niederrad](https://en.wikipedia.org/wiki/Niederrad), [Lyoner Quartier](https://de.wikipedia.org/wiki/Lyoner_Quartier),
[Oberrad](https://de.wikipedia.org/wiki/Frankfurt-Oberrad), [Riederwald](https://de.wikipedia.org/wiki/Frankfurt-Riederwald),
[Fechenheim](https://de.wikipedia.org/wiki/Frankfurt-Fechenheim), [Dornbusch](https://de.wikipedia.org/wiki/Frankfurt-Dornbusch),
[Eckenheim](https://en.wikipedia.org/wiki/Eckenheim),
high-rises: [Junior-Haus](https://de.wikipedia.org/wiki/Junior-Haus), [Liste der Hochhäuser](https://de.wikipedia.org/wiki/Liste_der_Hochhäuser_in_Frankfurt_am_Main),
[Bankenviertel](https://de.wikipedia.org/wiki/Frankfurter_Bankenviertel); roofs: [Flachdach](https://de.wikipedia.org/wiki/Flachdach),
[Nachkriegsmoderne](https://de.wikipedia.org/wiki/Nachkriegsmoderne).
Gaps: frankfurt.de pages blocked automated reading; war damage is not documented for Bornheim, Gutleutviertel,
Fechenheim, Dornbusch, Niederrad; Dornbusch and Sachsenhausen Süd have one source each.

## Viewer (final, 2026-11-14)
The slider opens with the "history" toggle in the control column (off by default); landmark cards always show the
checked block. Owner picked variant c1 (not built yet = paper + thin ghost outline). DECISIONS T35-T37.

## Key moments (slider ◀ / ▶ and play; 2026-11-14)
26 moments in config `history.ui.moments` (sorted by the slider year they glide to). Each one changes something visible
on the centre map: the pipeline counts the buildings of its focus that appear (or whose earlier house appears / burns)
since the previous moment and warns at 0; the camera fits the box of exactly those buildings, or flies to the one
landmark. The old one-by-one reconstruction steps (Paulskirche 1948, Römer 1955, Ostzeile 1984, Technisches Rathaus 1974)
are merged into "rebuilding 1948-1960s" and "Neue Altstadt 2018". The slider now opens at the first moment (it used to
start at a fixed 1850, a leftover from the first mockup).

| Years | What | Where (camera) | Sources (2 each; "landmark table" = de + en Wikipedia / Wikidata rows above) |
|---|---|---|---|
| 1180-1300 | Staufen wall ~1180; old town fills; St. Leonhard 1219; Nikolaikirche ~1290 | Altstadt | [Staufenmauer](https://de.wikipedia.org/wiki/Staufenmauer), LfDH Staufenmauer text ("um 1180"), [Altstadt en](https://en.wikipedia.org/wiki/Altstadt_(Frankfurt_am_Main)); Leonhard / Nikolaikirche: landmark table |
| 1333 | Ludwig the Bavarian lets the city triple its area: Neustadt | Innenstadt | [Innenstadt en](https://en.wikipedia.org/wiki/Innenstadt_(Frankfurt_am_Main)) ("began in the year 1333"), [Innenstadt de](https://de.wikipedia.org/wiki/Frankfurt-Innenstadt) ("auf das Dreifache") |
| 1405 | Römer bought as town hall | Römer | landmark table (de/en Wikipedia, Wikidata) |
| 1428 | Eschenheimer Turm finished | Eschenheimer Turm | landmark table + LfDH ("1426-28") |
| 1514 | Gothic Dom finished; coronations 1562-1792 | Dom | landmark table + LfDH |
| 1681 | Katharinenkirche built (1678-81) | Katharinenkirche | landmark table |
| 1730 | Hauptwache (1729-30, J. J. Samhaimer) | Hauptwache | landmark table + LfDH An der Hauptwache 15 |
| 1804-1812 | walls razed into the Wallanlagen; Nebbiensches Gartenhaus 1810 | Bockenheimer Anlage | [Wallanlagen](https://de.wikipedia.org/wiki/Frankfurter_Wallanlagen) (lead says 1804-1812, history section 1806-1812: both kept as 1804-1812), [Innenstadt en](https://en.wikipedia.org/wiki/Innenstadt_(Frankfurt_am_Main)) ("In 1804 ... removal"); Gartenhaus: landmark table + LfDH ("um 1810") |
| 1848 | first German parliament in the Paulskirche (built 1789-1833) | Paulskirche | landmark table |
| 1879-1880 | Börse 1879, Alte Oper 1880 | Opernplatz / Börsenplatz | landmark table |
| 1850-1905 | Westend villas and town houses | Westend Süd | era table (estimates), notes `HISTORY_ERAS_NOTES.md` |
| 1888 | Hauptbahnhof opens; Bahnhofsviertel 1889-1915 | Bahnhofsviertel | landmark table; [Bahnhofsviertel]({E}Bahnhofsviertel) + notes |
| 1870-1914 | Gründerzeit Nordend | Nordend West / Ost | [Nordend en](https://en.wikipedia.org/wiki/Nordend_(Frankfurt_am_Main)) + notes |
| 1870-1914 | Ostend, Bornheim | Ostend, Bornheim | [Ostend](https://de.wikipedia.org/wiki/Frankfurt-Ostend), [Bornheim](https://de.wikipedia.org/wiki/Frankfurt-Bornheim) + notes |
| 1870-1912 | Sachsenhausen grows | Sachsenhausen Nord | [Sachsenhausen de](https://de.wikipedia.org/wiki/Frankfurt-Sachsenhausen) / [en](https://en.wikipedia.org/wiki/Sachsenhausen_(Frankfurt_am_Main)) |
| 1920s-30s | estates south of Sachsenhausen | Sachsenhausen Süd | [Sachsenhausen de](https://de.wikipedia.org/wiki/Frankfurt-Sachsenhausen) (one source only, see notes) |
| March 1944 | air raids burn out old town + inner city (~90 % inside the ring) | Altstadt, Innenstadt | [Luftangriffe auf Frankfurt](https://de.wikipedia.org/wiki/Luftangriffe_auf_Frankfurt_am_Main), [Altstadt de](https://de.wikipedia.org/wiki/Frankfurt-Altstadt); LfDH texts ("1944 zerstört") |
| 1948-1960s | rebuild: Paulskirche 1948, Römer 1955, modern inner city | Innenstadt, Altstadt | landmark table; era table |
| 1974-1978 | first bank towers: City-Haus 1974, WestendGate 1976, Eurotower 1977, Silberturm 1978 | Westend / Bankenviertel | landmark table |
| 1990 | Messeturm, Europe's tallest until 1997 | Messe | landmark table |
| 1997 | Commerzbank Tower (Europe's tallest until 2003) | Bankenviertel | landmark table |
| 1999 | Main Tower finished (opened Jan 2000) | Bankenviertel | landmark table |
| 2005-2020 | Europaviertel on the old freight yard; Tower 185 2011 | Europaviertel east end | [Europaviertel](https://en.wikipedia.org/wiki/Europaviertel) + notes; Tower 185: landmark table |
| 2014 | ECB tower | Ostend | landmark table |
| 2018 | Neue Altstadt opens (Ostzeile rebuilt 1981-84) | Dom-Römer | old-town table above |
| 2019-2022 | Omniturm 2019, Grand Tower 2020, ONE 2022 | Bankenviertel / Europaviertel | landmark table |

Fixes found while checking: 1333 = the city area **tripled** (not doubled); wall razing 1804 or 1806 to 1812 (sources
differ, shown as 1804-1812).
