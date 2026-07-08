---
name: health-overview
description: >-
  Holistic health panorama from all available data: pull signals by system,
  compare with reference ranges, identify trends vs. single-point values,
  output a plain-language summary with a traffic-light table, and persist as
  a type:analysis record. Run every 3–6 months or after a new set of exams.
  Invoke with /health-overview.
model: sonnet
---

# health-overview

Produce a **holistic health panorama** for the maintainer, in plain Portuguese,
framed as a doctor would explain to a patient — no jargon, trends over absolutes,
no diagnosis, actionable follow-up items. Save the result as a dated
`type: analysis` record.

Prime directives apply throughout: privacy (output under `data/` only), no
silent corrections, no diagnosis, hypotheses only.

---

## Step 1 — load context

Read the static profile for demographic context (age, sex, height, conditions):

```bash
cat data/profile.md
```

List active meds (context for interpreting some labs, e.g. statins → LDL,
PPIs → B12 absorption):

```bash
python3 med.py list
```

---

## Step 2 — pull signals by system

Run each group below. For each, you'll have the full history; focus on the
**most recent value** and the **direction of the last 3+ readings**.

### 2a. Cardiovascular fitness (Garmin — recent 30 days)

```bash
python3 signals.py resting_hr
python3 signals.py hrv_weekly_avg
python3 signals.py vigorous_intensity_min
python3 signals.py moderate_intensity_min
python3 signals.py activity_duration_min
python3 signals.py activity_count
```

Reference (52yo male athlete context):
- Resting HR: <60 good, <50 excellent, <45 exceptional
- HRV: 50–70 ms typical for 50s; >70 excellent; trend matters more than absolute
- Activity: ≥150 min/week moderate or ≥75 min/week vigorous = WHO minimum

### 2b. Sleep quality (Garmin — recent 30 days)

```bash
python3 signals.py sleep_score
python3 signals.py sleep_duration_h
python3 signals.py deep_sleep_h
python3 signals.py rem_sleep_h
python3 signals.py body_battery_high
```

Reference:
- Duration: 7–9h recommended; <6h consistently = concern
- Sleep score: Garmin scale; <60 poor, 60–79 fair, ≥80 good
- Deep sleep: ideally 15–20% of total (1–1.5h)
- REM: ideally 20–25% of total

### 2c. Metabolic / glucose

```bash
python3 signals.py glicose
python3 signals.py hba1c
python3 signals.py glicose_media_estimada
```

Reference (fasting):
- Glucose: 70–99 mg/dL normal; 100–125 pre-diabetes; ≥126 diabetes
- HbA1c: <5.7% normal; 5.7–6.4% pre-diabetes; ≥6.5% diabetes

### 2d. Lipid panel

```bash
python3 signals.py colesterol_total
python3 signals.py ldl_colesterol
python3 signals.py ldl
python3 signals.py hdl_colesterol
python3 signals.py hdl
python3 signals.py nao_hdl_colesterol
python3 signals.py nao_hdl
python3 signals.py triglicerides
python3 signals.py vldl_colesterol
python3 signals.py vldl
```

Reference (adult male, on statin if applicable):
- LDL: <100 desirable; <70 target if on statin for risk; >130 concern
- HDL: >40 minimal; >60 protective
- Triglycerides: <150 normal; <100 excellent
- Non-HDL: LDL target + 30
- Note: if Rusovas (rosuvastatin) is active, check how many weeks since start

### 2e. Liver

```bash
python3 signals.py gama_gt
python3 signals.py tgo_ast
python3 signals.py tgp_alt
python3 signals.py fosfatase_alcalina
python3 signals.py bilirrubina_total
python3 signals.py bilirrubina_direta
python3 signals.py albumina
```

Reference (male):
- GGT: <50 U/L (some labs up to 60); persistently >60 = investigate
- AST/TGO: <40 U/L
- ALT/TGP: <41 U/L
- Statins can mildly raise transaminases in first months

### 2f. Kidney

```bash
python3 signals.py creatinina
python3 signals.py ureia
python3 signals.py egfr
python3 signals.py acido_urico
```

Reference:
- Creatinine: 0.7–1.2 mg/dL (male); creatine supplementation can raise it ~0.1–0.2
- eGFR: ≥90 normal (G1); 60–89 mild reduction (G2); <60 = kidney disease staging
- Uric acid: <7.0 mg/dL male; >6.0 warrants monitoring; >7.0 = hyperuricemia

### 2g. Thyroid

```bash
python3 signals.py tsh
python3 signals.py t3_livre
python3 signals.py t4_livre
```

Reference:
- TSH: 0.4–4.0 uUI/mL (functional: 1.0–2.5 optimal for many)
- Free T4: 0.8–1.8 ng/dL
- Free T3: 2.3–4.2 pg/mL

### 2h. Hormones

```bash
python3 signals.py testosterona_total
```

Reference (male, age-adjusted):
- At 50: 300–900 ng/dL is the broad range; 400–700 is typical for healthy 50s
- Decline: ~1–2%/year after 40 is normal; >25% drop in 6 months = investigate

### 2i. Inflammation / immune

```bash
python3 signals.py pcr
python3 signals.py vhs
python3 signals.py leucocitos
python3 signals.py neutrofilos
python3 signals.py linfocitos
python3 signals.py plaquetas
```

Reference:
- CRP: <0.3 mg/dL normal; 0.3–1.0 low-grade; >1.0 elevated
- WBC: 4.0–11.0 × 10³/μL
- Platelets: 150–400 × 10³/μL

### 2j. Iron / B vitamins

```bash
python3 signals.py ferritina
python3 signals.py vitamina_b12
python3 signals.py acido_folico
```

Reference (male):
- Ferritin: 12–300 ng/mL; >300 elevated; investigate if persistent without inflammation
- B12: 200–900 pg/mL; <300 functional depletion risk (especially on PPI)
- Folate: >5.9 ng/mL adequate; >10 optimal

### 2k. Prostate

```bash
python3 signals.py psa_total
python3 signals.py psa_livre
```

Reference (50–59yo male):
- PSA total: <3.5 ng/mL (age-adjusted; some labs use <4.0)
- PSA velocity: >0.75 ng/mL/year = concern regardless of absolute value
- Free/total ratio: <10% raises suspicion; >25% reassuring

### 2l. Body composition (InBody)

```bash
python3 signals.py weight
python3 signals.py body_fat_pct
python3 signals.py skeletal_muscle_mass
python3 signals.py bmi
python3 signals.py nivel_gordura_visceral
python3 signals.py taxa_metabolica_basal
```

Reference (male, 181 cm):
- BMI: <25 normal; 25–30 overweight; >30 obese (crude — use with body fat %)
- Body fat %: 10–20 fit male; 20–25 acceptable; >25 high
- Skeletal muscle: stable or growing = good; declining = sarcopenia risk
- Visceral fat: Tanita/InBody level ≤9 normal; ≤4 excellent
- Note InBody date — if >6 months old, flag as stale

### 2m. Electrolytes / minerals (if in recent panel)

```bash
python3 signals.py sodio
python3 signals.py potassio
python3 signals.py magnesio
python3 signals.py calcio
python3 signals.py fosforo
```

Reference: standard lab ranges; deviations usually clinically driven.

---

## Step 3 — synthesize the panorama

Write the panorama in **Portuguese**, plain language, doctor-to-patient tone.
Structure:

```
# Panorama de Saúde — [Month Year]

[2-sentence framing: who, data window, key highlight]

## [System] — [Verde / Amarelo / Laranja / Vermelho]
[2–4 sentences. Lead with the trend, not the number. End with action or "nada a fazer".]

...one section per system with data ...

## Resumo Semáforo
[Table: Área | Status | Próximo passo]

## Cinco Pontos para o Próximo Médico
[Numbered list, concrete and actionable]
```

**Tone rules:**
- No jargon without explanation ("GGT, que mede o fígado", not just "GGT")
- Numbers in parentheses for context, not as the lead
- Trends beat single points: "vem subindo consistentemente" > "está em 1.69"
- "Discutir com médico" or "pedir exame" — never "você tem X" or "isso indica Y"
- Focus on what's present/current; only mention historical alerts if they've resolved
  in a way that needs context (e.g., "GGT já foi 329 em 2014, hoje está em 82")

**Traffic light rules:**
- Verde: within normal range, stable or improving
- Amarelo: borderline OR trending wrong direction OR needs re-test to confirm
- Laranja: clearly outside range but not acute; action needed soon
- Vermelho: significantly outside range or rapid worsening; prompt action

**Metrics with no recent data:** note "sem dado recente — pedir no próximo exame" rather than silently skipping.

---

## Step 4 — save as analysis record

Compute today's date. Save under `data/records/analysis/<year>/`:

```
data/records/analysis/YYYY/YYYY-MM-DD-health-overview.md
```

Front-matter template:

```yaml
---
schema_version: 1
type: analysis
date: YYYY-MM-DD
title: "Panorama de Saúde — Month Year"
needs_review: true
cites:
  - signal:resting_hr@<start>..<end>
  - signal:hrv_weekly_avg@<start>..<end>
  - signal:glicose@<start>..<end>
  - signal:hba1c@<start>..<end>
  - signal:ldl@<start>..<end>
  - signal:gama_gt@<start>..<end>
  - signal:creatinina@<start>..<end>
  - signal:egfr@<start>..<end>
  - signal:testosterona_total@<start>..<end>
  - signal:ferritina@<start>..<end>
  - signal:psa_total@<start>..<end>
  - signal:body_fat_pct@<start>..<end>
  - signal:weight@<start>..<end>
  - signal:sleep_score@<start>..<end>
  # ... add others pulled
data_window:
  labs: <earliest lab date>..<latest lab date>
  garmin: <garmin start>..<garmin end>
  inbody: <inbody date>
---

## Structured

```yaml
systems_reviewed:
  - cardiovascular
  - sleep
  - metabolic
  - lipids
  - liver
  - kidney
  - thyroid
  - hormones
  - inflammation
  - iron_vitamins
  - prostate
  - body_composition
traffic_light:
  verde: [list]
  amarelo: [list]
  laranja: [list]
  vermelho: [list]
top_actions:
  - "..."
  # up to 5
` ``
```

Body: the full panorama text from Step 3.

---

## Step 5 — wrap up

1. Tell the user where the record was saved and that `review.py` will surface it.
2. Offer to export to PDF: "Quer que eu exporte para PDF para imprimir?"
3. If the user already asked for PDF in the same invocation, run:
   ```bash
   python3 ~/.claude/skills/md-to-pdf/md_to_pdf.py <record_path> ~/Desktop/health-overview-YYYY-MM-DD.pdf --title "Panorama de Saúde — Month Year"
   ```

---

## Notes

- **Do not diagnose.** Every finding is a hypothesis to discuss with a doctor.
- **Do not silently correct values.** If a number looks wrong (unit mismatch,
  implausible), flag it and ask.
- **Signals.db is a cache.** If a metric is missing that should exist, note it
  rather than inventing a value.
- **InBody staleness:** if the most recent InBody is >6 months old, flag it as
  stale and recommend a new scan.
- **Statin lag:** if a statin was started <3 months ago, LDL/total cholesterol
  from before the start date are NOT the post-treatment baseline — say so clearly.
- The maintainer logs surfing sessions as `open_water_swimming` in Garmin —
  treat those as cardio/endurance activity.
