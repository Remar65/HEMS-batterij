# HEMS Batterij

Eigen Home Assistant-integratie voor de aansturing van de twee Marstek Venus E-thuisbatterijen
(M1 = V2, M2 = V3, via Modbus op LilyGo/ESPHome), als opvolger van HomeBatteryControl (HBC).

> **Standaard kijkt HEMS alleen mee.** De integratie leest prijzen, zon, P1 en de batterijen,
> maakt een plan en rekent uit wat zij zou doen. Sinds v0.3 kan HEMS ook zelf sturen, maar
> alleen de batterijen die je in de opties aanwijst (*Door HEMS gestuurde batterijen*) en
> alleen zolang de schakelaar **HEMS stuurt** aan staat. Allebei staan standaard uit. Alleen
> `actuator.py` roept services aan; `tests/test_no_writes.py` bewaakt dat.

## Sturen (v0.3, zonder HBC sinds v0.9)

HEMS stuurt beide batterijen (M1 en M2) zelfstandig. Sinds v0.9.0 leest de integratie niets
meer van HomeBatteryControl (HBC): HBC mag dus helemaal weg.

- HEMS zet `select.<batterij>_forcible_charge_discharge` (stop/charge/discharge) en het
  bijbehorende `number.<batterij>_forcible_charge_power` / `_discharge_power`. Er wordt
  alleen geschreven als de batterij iets anders doet dan gevraagd.
- **Andere regelaar op dezelfde P1-meter.** Stuurt iets anders een batterij die HEMS niet
  aanstuurt (> 50 W), dan pakt HEMS maar de helft van de P1-afwijking op en werkt het nooit
  tegen de richting van die andere batterij in.
- **Nu laden (knop).** Schakelaar *Nu laden* laadt de gestuurde batterijen met vol vermogen,
  ook uit het net, tot het percentage van *Nu laden tot* (standaard 100%, nooit boven de eigen
  laadgrens van een batterij). Bedoeld voor onverwacht verbruik op een duur moment. Werkt alleen
  als *HEMS stuurt* aan staat, gaat vanzelf uit zodra het doel bereikt is en blijft niet bewaard
  over een herstart. Daarna volgt HEMS weer het plan.
- **Warm water uit het net.** Maakt de warmtepomp warm water (`sensor.warmtepomp_vermogen_warm_water`
  boven 300 W), dan dekt de batterij die piek niet zolang het plan later nog wil ontladen tegen een
  prijs die minstens de handelsmarge hoger is. Die run zit niet in het huisprofiel, dus de planner
  heeft hem niet ingepland; zonder deze regel is de energie weg voor de dure uren. De batterij blijft
  wel het gewone verbruik dekken en zon-overschot opslaan, en gaat nooit uit het net laden. Uit te
  zetten in de opties (*Warm water uit het net als de batterij later meer opbrengt*).
- **Stilzetten.** Schakelaar uit, integratie herladen of HA afsluiten, batterij in alarm of
  zonder verse gegevens: de gestuurde batterij gaat naar `stop`.
- **Vergelijking blijft.** Tijdens het sturen houdt de schaduwbatterij bij wat dezelfde
  batterijen hadden gedaan met alleen simpel zelfverbruik (overschot opslaan, tekort uit de
  batterij, nooit netladen of verkopen). "Besparing HEMS vandaag" toont dan HEMS echt tegenover
  zelfverbruik op papier: wat het plannen bovenop gewoon zelfverbruik oplevert.

## Wat het doet

**Planner (elk kwartier en zodra er nieuwe prijzen zijn).** Over alle bekende
Zonneplan-kwartierprijzen zoekt de planner het goedkoopste schema voor de twee batterijen
samen. Hij rekent met:

- inkoopprijs per kwartier, en terugleverprijs (tot het einde van de saldering gelijk aan de
  inkoopprijs, daarna de kale prijs; datum en aan/uit instelbaar);
- zonverwachting van Helios Forecast (per kwartier, per panelenveld opgeteld); als een van de
  Helios-velden geen verwachting heeft, valt HEMS terug op Solcast (halfuurs). De gebruikte bron
  staat in het attribuut `zonbron` van *Verwachte besparing plan* en in het beslislog;
- verwacht huisverbruik uit een zelflerend profiel per kwartier van de week (begint op 400 W
  en leert vanaf dag één bij);
- het gemeten round-trip-rendement per batterij (lifetime-sensor, nu ca. 79,5 % en 83 %);
- slijtage per ontladen kWh (uit `input_number.batterij_slijtagekosten`, nu 4,7 ct);
- de laad/ontlaadgrenzen en SoC-grenzen die op de batterijen zelf staan.

Daarnaast geldt Marco's rangorde, als marges in dezelfde afweging (instelbaar):

- **Zon eerst** (10 ct/kWh): zon-overschot terugleveren terwijl het opgeslagen had kunnen
  worden telt als nadeel, zodat zon bijna altijd de batterij in gaat.
- **Handelsdrempel** (3 ct/kWh): laden uit en ontladen naar het net alleen als het per kWh
  minstens zoveel meer oplevert dan verliezen + slijtage. Kleine dagwinstjes vallen zo weg.

Verkopen aan het net terwijl er later die dag nog zon-overschot komt, telt even zwaar als zon
terugleveren. Anders zou "zon eerst" de planner verleiden om 's ochtends de batterij te verkopen
alleen om ruimte te maken voor de zon; nu beslist dan alleen het echte prijsverschil.

Wat aan het einde van de horizon nog in de batterij zit krijgt een restwaarde, zodat hij niet
om middernacht leeggegooid wordt omdat de prijzen van morgen nog onbekend zijn.

**Prijsvoorspelling (v0.4).** Na de bekende Zonneplan-prijzen kijkt de planner tot 7 dagen verder
met een voorspelde prijs per uur. Bron is jeroen.nl (publieke MCP-server, gratis voor eigen
domotica, elk uur één aanroep; kale beursprijs NL met een 80%-band uit een weer-ensemble). Lukt dat
niet, dan EpexPredictor via de ingestelde URL. De kale
prijs wordt omgerekend naar Zonneplan met een verhouding die HEMS leert uit de uren waarvoor beide
bekend zijn. HEMS bewaart elke dag de voorspelling en legt die later naast de echte prijzen, per
aantal dagen vooruit. Daaruit volgen twee vertrouwens (v0.9.1): een voor het **daggemiddelde**
(fout tegenover "het wordt net zo duur als de prijzen die nu bekend zijn") en een voor het
**patroon** binnen de dag (fout per uur in de afwijking van het daggemiddelde, tegenover de
spreiding van de echte prijzen). Het voorspelde daggemiddelde schuift met het eerste vertrouwen
naar de bekende prijzen, de pieken en dalen met het tweede naar het daggemiddelde. Fouten worden
afgekapt (10 ct per uur, 8 ct per daggemiddelde), zodat een onverklaarbare piekdag niet al het
vertrouwen wegvaagt. Zo telt "morgen is gemiddeld duurder" mee, ook als de uurpieken onzeker zijn,
en houdt een onzekere dag weinig prijsverschil over. De planner laadt dus alleen "voor over een paar dagen" als dat ook na
demping, rendement, slijtage en handelsmarge nog loont. Er wordt elk kwartier opnieuw gepland;
de voorspelling beslist alleen of er nu geladen of vastgehouden wordt. Attribuut `prijsvoorspelling`
van *Verwachte besparing plan* toont bron, horizon, per voorspelde dag gemiddelde, laagste en
hoogste prijs met de 80%-band, en per dag vooruit het vertrouwen (`vertrouwen` voor het niveau,
`vertrouwen_patroon` voor het patroon), de fout en hoe vaak de echte prijs
binnen de band viel (`binnen_band_pct`, hoort rond 80% te liggen). De band stuurt de planner nog
niet: eerst meten of hij klopt. Plan-stappen op voorspelde prijzen hebben `voorspeld: true`.
Beide bronnen zijn uit te zetten in de opties.

**Verwarming uit het weer (v0.4.1).** Het huisprofiel leert het verbruik *zonder* verwarming;
de stroom voor verwarming (`sensor.warmtepomp_vermogen_verwarming`) leert HEMS apart. Per dag
bewaart het de kWh verwarming naast de gemiddelde buitentemperatuur (uurtemperatuur van
Open-Meteo voor de locatie van Home Assistant, elk uur opgehaald). Een lijn door die dagen (kouder
= meer kWh) geeft de verwachte kWh voor elke dag in de weersverwachting, verdeeld over de uren
volgens het geleerde patroon (apart voor koude en zachte dagen; de vloerbuffer stookt nu vooral
op goedkope uren, dat komt vanzelf mee). Met minder dan 7 dagen, of minder dan 3 stookdagen,
telt het gemeten daggemiddelde. Attribuut `verwarming` op *Verwachte besparing plan* toont de
lijn en per dag de buitentemperatuur en verwachte kWh. Uit te zetten in de opties.

**Zelflerend warmtemodel (v0.5.0, alleen meekijken).** HEMS legt per uur vast wat de
warmtepomp, het huis en het boilervat deden (ebusd-warmte, eigen kWh-meter, woonkamer, keuken,
VRC-voeler, vat, zon, vloerbuffermodus) en leert daaruit, over de laatste 45 dagen:

- de COP per buitentemperatuur, apart voor verwarming en warm water. Warmte = ebusd-opbrengst (alleen buitenlucht) plus de compressorstroom, dus wat het water meekrijgt (sinds v0.10.5; oudere uren worden bij het laden omgerekend);
- het huis: warmteverlies (W per graad), kWh warmte per graad kamer en welk deel van de warmte
  pas 1 tot 2 uur later in de kamer aankomt (nawarmen van de dekvloer). Uren met de houtkachel
  (VRC-voeler meer dan 1 graad warmer dan de keuken) tellen niet mee;
- het vat: afkoeling per uur buiten laden en tappen, kWh stroom per graad, en op welke uren er
  getapt wordt;
- boven (v0.5.2): werkkamer en slaapkamer apart, hoe snel ze afkoelen, hoeveel ze opwarmen
  per kWh warmte en wat de houtkachel beneden er boven aan doet;
- ontdooien (v0.5.1): per klasse buitentemperatuur en luchtvochtigheid (uit de
  SwitchBot-buitensensor, anders de weersentiteit) hoeveel minuten per draaiuur de warmtepomp ontdooit, en hoeveel COP
  ontdooiweer (-2 tot 5 °C, vochtigheid vanaf 90%) kost ten opzichte van uren zonder ontdooien.

Uit het geleerde maakt het voorstellen ten opzichte van wat nu in de automatiseringen staat
(COP-formules, marge voor de afkoeling van het vat, voorsprong naverwarming, ontdooistraf
voor vloer vooruit laden en warm water). Niets wordt
automatisch aangepast. Sensoren *Warmtemodel geleerd* (uren, met alles als attributen) en
*Warmte-voorstellen* (aantal, met de lijst als attribuut).

Elk kwartier krijgt een modus met een leesbare reden:

| Modus | Betekenis |
| --- | --- |
| `zelfverbruik` | P1 naar 0 regelen: overschot opslaan, tekort uit de batterij (eventueel met laadlimiet) |
| `net_laden` | met vast vermogen laden, ook uit het net, omdat het prijsverschil de verliezen + slijtage ruim dekt |
| `verkopen` | met vast vermogen ontladen, ook naar het net |
| `vasthouden` | niet ontladen; energie bewaren voor een duurder moment. Zon-overschot mag er wel in |
| `vangnet` | data ontbreekt of een batterij geeft een alarm: niets voorstellen |

**Snelle regellus (elke 5 seconden).** Rekent op basis van de modus en de P1-meting het
gewenste totaalvermogen uit en verdeelt dat over M1 en M2: kleine vermogens naar één batterij
(Marsteks zijn bij laag vermogen inefficiënt; bij ontladen de volste, bij laden de leegste,
bij gelijke stand die met het beste rendement), grotere vermogens naar rato van beschikbare
energie of ruimte, binnen de limieten per batterij.

**Vangnetten.** P1 ouder dan 30 s, batterijdata ouder dan 120 s, BMS-beveiliging,
communicatiefout, over/onderspanning, te warm/koud, RS485-besturing uit: die batterij doet niet mee, en zonder P1 of
zonder bruikbare batterij wordt niets voorgesteld. Is Zonneplan niet bereikbaar (bijvoorbeeld
zonder internet), dan plant hij door met de laatst bekende prijzen, ook na een herstart; attribuut
`prijsbron` van Verwachte besparing laat dat zien. Zijn er helemaal geen prijzen meer, dan valt hij
terug op gewoon zelfverbruik. Laden wordt teruggeschroefd als de netafname boven
16 kW (3x25A met marge) zou komen. Levert een batterij 30 s lang duidelijk minder dan gevraagd
(bijvoorbeeld een Venus E V3 die na een storing op 800 W ontladen blijft hangen), dan geldt wat hij
wél levert als grens en gaat de rest naar de andere batterij; na een half uur probeert HEMS het
opnieuw met de ingestelde grens.

**Schaduwbatterij (meekijkmodus).** Het voorstel rekent met de echte stand van de batterijen
(die een andere regeling bepaalt): "wat zou HEMS nu doen met deze batterij". Daarmee is de besparing van HEMS
niet los te meten, want de stand komt van die andere regeling. Daarom rekent HEMS er een tweede, losse
berekening naast: een schaduwbatterij met een laadstand op papier die alleen verandert door
HEMS' eigen schaduwvoorstellen (met het gemeten rendement, binnen de min/max-grenzen), met een
eigen plan. Met die voorstellen worden de netkosten berekend die er met HEMS aan het stuur
waren geweest, zodat de besparing van HEMS eerlijk naast die van de echte regeling staat. De schaduw begint
bij de echte stand en blijft een herstart over; na meer dan 2 uur stilstand begint hij opnieuw
bij de echte stand.

**Beslislog.** Elke modus-wissel en elk nieuw plan komt met reden in het attribuut `beslislog` van de modus-sensor en in het HA-log.

## Warm water op eigen zon (v0.11, alleen rekenen)

Vanaf 2027 is een kWh eigen zon zelf gebruiken meer waard dan terugleveren. De
warmwaterplanner (`warmwaterplanner.py`) kiest per dag het goedkoopste blok van 2 uur om het
vat te laden: stroom = warmte per lading / COP (geleerd voor warm water, anders 2,3 + 0,05 x T);
het deel dat het verwachte zon-overschot dekt kost de terugleverprijs, de rest de inkoopprijs.
Dekt de zon minstens 80%, dan adviseert hij de zonbuffer (55 in plaats van 50 °C) en noemt hij
de uren erna waarin het element (1500 W) loont. Sensor `sensor.hems_batterij_warmwaterplan`
toont het advies en vergelijkt met het blok dat de automatisering koos
(`input_datetime.warm_water_blok_start`). Er wordt nog niets gestuurd.

## Entiteiten

| Entiteit | Inhoud |
| --- | --- |
| Modus | huidige modus; attributen: reden, plan (komende 12 uur), beslislog |
| Voorgesteld vermogen | totaal (+ ontladen, − laden), met verdeling per batterij |
| Voorgesteld vermogen marstek_m1 / _m2 | wat deze integratie per batterij zou instellen |
| Werkelijk batterijvermogen | wat de batterijen nu echt doen |
| Afwijking t.o.v. voorstel | werkelijk − voorstel, om naast elkaar te leggen |
| Huisverbruik | net + zon + batterij; attribuut: hoeveel van het profiel al geleerd is |
| Energie in batterijen | kWh in beide samen, en verwachte stand aan het einde van het plan |
| Verwachte besparing plan | t.o.v. geen batterij, over de bekende prijzen |
| Netkosten vandaag | werkelijke netkosten op basis van P1 × kwartierprijs |
| Besparing batterijen vandaag | netkosten zonder batterij − met batterij (zoals nu gestuurd) |
| Energie in schaduwbatterij | laadstand als HEMS de batterijen zelf had aangestuurd; attributen: echte stand, schaduwvoorstel en -modus |
| Besparing HEMS vandaag (schaduw) | netkosten zonder batterij − met HEMS; attributen: netkosten met HEMS en met zelfverbruik, verschil |
| Terugverdientijd | aanschafprijs ÷ gemeten besparing per jaar (pas zinvol na een paar weken) |
| Rendement (gemeten) | gewogen round-trip-rendement en gebruikte slijtage |
| Minimale spread nu | break-even prijsverschil voor laden uit het net, in ct |
| Warmtemodel geleerd | uren gemeten; attributen: COP verwarming en warm water, huis, vat, laden, ontdooien, boven |
| Warmte-voorstellen | aantal voorstellen; attribuut: de voorstellen met reden en zekerheid |
| Meekijkmodus | aan zolang HEMS niets stuurt |
| HEMS stuurt (schakelaar) | aan = de gekozen batterijen volgen HEMS; attributen: gestuurde batterijen, actief |
| Vangnet | aan als er iets ontbreekt of een alarm is; attribuut: redenen |

## Installeren

HACS ondersteunt geen privé-repositories. Er zijn twee manieren:

1. **Repository openbaar maken** (er staan geen wachtwoorden of sleutels in) en in HACS
   toevoegen via *Custom repositories* → `https://github.com/Remar65/HEMS-batterij`,
   type *Integration*. Updates komen dan vanzelf via HACS.
2. **Handmatig**: de map `custom_components/hems_batterij` kopiëren naar
   `/config/custom_components/` (via Samba of de File editor) en HA herstarten.

Daarna: *Instellingen → Apparaten en diensten → Integratie toevoegen → HEMS Batterij*.
De standaardwaarden zijn al ingevuld voor deze installatie (P1 van HomeWizard,
APsystems- en Enphase-kWh-meters, Zonneplan, Helios en Solcast, `marstek_m1, marstek_m2`).
In de opties kies je de zonbron (`helios` of `solcast`) en de Helios-sensoren.

## Plan van aanpak

1. **v0.1 meekijken**: plan en voorstel naast HBC, besparing en afwijking volgen.
2. Vergelijken over een paar weken: werkelijke netkosten vs. wat het plan verwachtte.
3. **Overnemen per batterij, alleen na akkoord** (v0.3): eerst M2, HBC blijft terugval voor M1.
4. Saldering per 1-1-2027: terugleverprijs daarna instellen op wat Zonneplan dan vergoedt.

## Ontwikkelen

```bash
pip install -r requirements_test.txt ruff
ruff check . && pytest -q
```

De planner, regellus, prijs- en voorspellingslogica zijn gewone Python-modules zonder
Home Assistant-afhankelijkheden en hebben eigen unit tests.
