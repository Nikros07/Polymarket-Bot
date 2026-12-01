# Kalshi-Runde 3 (H9–H12): Bestätigung auf frischen Daten

Frische Märkte: eröffnet ab 2026-10-28 (Wetter: Events ab 2026-10-29), abgerechnet bis zum Lauf. Breit: 1493 Märkte, Wetter: 1344 Märkte. Auswahl vorher auf den alten Daten (1143 breit, 924 Wetter), festgeschrieben in `results/r3_selection.json`.
Kosten: echter Briefkurs + Kalshi-Taker-Gebühr. Bonferroni: p ≤ 0.0071 (7 Varianten).

## Ergebnis (frische Daten, einmal geprüft)

| Hypothese | Variante | Trades | Events | Ø Ertrag pro € | 95 %-Intervall | p-Wert | Treffer | Ø Preis | Urteil |
|---|---|---|---|---|---|---|---|---|---|
| H9 | – | – | – | – | – | – | – | – | nicht prüfbar (auf alten Daten keine Variante mit ≥ 30 Trades) |
| H10 | ruhig_90_98 | 197 | 89 | -8.38 % | [-14.66 %, -2.20 %] | 0.9968 | 87.8 % | 94.2 % | verworfen |
| H11 | – | – | – | – | – | – | – | – | nicht prüfbar (auf alten Daten keine Variante mit ≥ 30 Trades) |
| H12 | unterkonf_55_80 | 672 | 342 | -14.79 % | [-20.43 %, -9.12 %] | 1.0000 | 61.3 % | 68.4 % | verworfen |

## Kontrollen (gleiche Einstiegszeitpunkte)

| Kontrolle | Trades | Ø Ertrag pro € | 95 %-Intervall |
|---|---|---|---|
| zufall@ruhig_90_98 | 200 | +42.94 % | [-11.00 %, +91.91 %] |
| immer_yes@ruhig_90_98 | 200 | +66.31 % | [-25.95 %, +176.25 %] |
| zufall@unterkonf_55_80 | 672 | -7.07 % | [-15.44 %, +1.51 %] |
| immer_yes@unterkonf_55_80 | 672 | +0.69 % | [-12.83 %, +13.74 %] |

## Kosten-Sensitivität (zusätzlicher Schlupf auf den Briefkurs)

| Hypothese | 0 ct | 1 ct | 2 ct | 3 ct |
|---|---|---|---|---|
| H9 | – | – | – | – |
| H10 | -8.38 % | -9.27 % | -10.15 % | -11.02 % |
| H11 | – | – | – | – |
| H12 | -14.79 % | -15.93 % | -17.05 % | -18.13 % |

## Auswahl auf den alten Daten (gesehen, nur zur Wahl)

| Hypothese | Variante | Trades | Ø Ertrag pro € | 95 %-Intervall | gewählt |
|---|---|---|---|---|---|
| H9 | endspurt_1d_80_95 | 3 | +5.36 % | [+0.94 %, +9.20 %] |  |
| H9 | endspurt_2d_65_90 | 4 | +13.16 % | [+6.75 %, +24.08 %] |  |
| H10 | ruhig_90_98 | 288 | -2.17 % | [-6.06 %, +0.96 %] | ja |
| H11 | eventsumme_03 | 0 | – | [–, –] |  |
| H11 | eventsumme_06 | 0 | – | [–, –] |  |
| H12 | unterkonf_60_85 | 630 | -5.74 % | [-11.88 %, -0.07 %] |  |
| H12 | unterkonf_55_80 | 586 | -3.73 % | [-9.67 %, +1.68 %] | ja |

## Alle Varianten auf frischen Daten (explorativ, kein Urteil)

Nicht gewählte Varianten werden hier nur gezeigt. Wer daraus eine neue Idee ableitet, braucht wieder neue Daten.

| Hypothese | Variante | Trades | Ø Ertrag pro € | 95 %-Intervall |
|---|---|---|---|---|
| H9 | endspurt_1d_80_95 | 10 | -4.22 % | [-22.17 %, +7.81 %] |
| H9 | endspurt_2d_65_90 | 25 | +2.87 % | [-14.75 %, +19.01 %] |
| H10 | ruhig_90_98 | 197 | -8.38 % | [-14.66 %, -2.20 %] |
| H11 | eventsumme_03 | 3 | -8.91 % | [-100.00 %, +173.28 %] |
| H11 | eventsumme_06 | 0 | – | [–, –] |
| H12 | unterkonf_60_85 | 716 | -13.22 % | [-18.54 %, -7.58 %] |
| H12 | unterkonf_55_80 | 672 | -14.79 % | [-20.43 %, -9.12 %] |

## H11 nebenbei (kein Urteil)

Event-Zeitpunkte mit vollständigen Kursen: 444, davon echte Arbitrage (nach Gebühr): 0. Ø Summe der YES-Mittelkurse: 1.016.

## Datenqualität

```
{
 "breit": {
  "ausgewählt": 1499,
  "mit Preisen": 1493,
  "ohne Preise verworfen": 6
 },
 "wetter": {
  "ausgewählt": 1344,
  "mit Preisen": 1344
 },
 "wetter_events_vollständig": 224,
 "geladen_utc": "2026-11-30T21:19:55+00:00"
}
```

Bekannte Schwächen: Volumenfilter nutzt Wissen vom Marktende; in einem Monat lösen sich vor allem kurze Märkte auf; nur Taker-Kosten, keine Maker-Simulation.
