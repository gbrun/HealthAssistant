---
schema_version: 1
type: profile
date_of_birth: YYYY-MM-DD
biological_sex: male          # male | female | other
height_cm: 175
blood_type: O+                # A+/A-/B+/B-/O+/O-/AB+/AB- | unknown
ethnicity: ""
smoking: never                # never | former | current
extraction_method: manual
extraction_confidence: 1.0
needs_review: false           # hand-authored — no extraction to review
reviewed_at: YYYY-MM-DD
---

# Profile

Static personal reference data, hand-authored (not extracted from a document).
Age is computed from `date_of_birth` at query time, never stored, so it stays
current. This block gives `ask` the demographic context it needs: reference
ranges and eGFR are sex- and age-specific; BMI uses `height_cm`.

Copy this file to `data/profile.md` and fill in your own values.

## Structured

```yaml
date_of_birth: YYYY-MM-DD
biological_sex: male
height_cm: 175
blood_type: O+
ethnicity: ""
allergies: none known         # list any drug or food allergies
smoking: never
alcohol: none                 # none | social | daily | former
chronic_conditions: []
  # - hypertension
  # - type 2 diabetes
  # - hypothyroidism
past_surgeries: []
  # - left knee ACL reconstruction (2015)
  # - appendectomy (2008)
family_history: ""
  # father: hypertension, type 2 diabetes
  # mother: breast cancer
```
