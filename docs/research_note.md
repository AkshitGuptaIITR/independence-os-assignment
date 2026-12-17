# Research note: pediatric asthma follow-up, from care gap to payment

**Scope.** One case: a child with asthma has an emergency department (ED) visit and needs a follow-up visit. This note explains how that visit moves through a US clinic, payer and quality program, which quality measure applies, and which billing and payer rules can stop or change the claim. Each rule is mapped to what our prototype does about it. Full decisions are in `ASSUMPTIONS.md`; numbers in brackets are the sources in section 6.

**Status:** draft, 2026-12-17. Items marked *[verify]* still need a final check against the primary source.

---

## 1. How the visit moves from care gap to payment

| # | Step | Who | What happens in a real US clinic | Our prototype |
|---|---|---|---|---|
| 1 | **ED visit** | Hospital | The child is seen in the ED for an asthma exacerbation. Hospitals whose EHR meets the federal standard must send an electronic event notification (ADT) at ED registration and discharge to the patient's primary care practice [16]. The health plan sees the ED claim weeks later. | Synthea ED encounter. Guardian runs as of the ED date. |
| 2 | **Care gap opens** | Clinic care team; health plan | The clinic (from the ADT notice) and the plan (from claims) see that a follow-up is due. For the plan this is the AAF-E measure: a follow-up with an asthma diagnosis within 30 days (section 2). | **Guardian** creates the gap with measure state, 30-day deadline and a separate clinical target. |
| 3 | **Outreach, scheduling, eligibility** | Front desk | The visit is booked, and coverage is checked on the date of service with a 270/271 eligibility transaction [18]. | Coverage check is rule R03. |
| 4 | **Pre-visit preparation** | Clinician, care team | Review of the ED visit, medications, controller adherence, triggers, and what is missing from the chart. | **Scribe** pre-visit checklist from chart facts. |
| 5 | **Visit and documentation** | Clinician | Ambient or manual documentation, then the clinician reviews and signs the note. | **Scribe** drafts a SOAP note from the transcript; every statement cites a transcript segment or chart record, or is marked not supported. |
| 6 | **Coding** | Clinician and/or coder | ICD-10-CM diagnoses follow the Official Guidelines for the date of service [8]. The office-visit level (CPT 99212–99215) is chosen by medical decision-making or time; procedures such as inhaler teaching (94664) only if documented. | Scribe proposes diagnoses; code checks in code; the **clinician** chooses the visit level and approves the claim content (hash-bound approval). |
| 7 | **Claim scrubbing and submission** | Biller / RCM | The claim is checked against payer and coding edits, then sent as an X12 837P through a clearinghouse [12, 13, 18]. | **RCM** checks R01–R13 before approval and G01 at submission; JSON packet mapped to CMS-1500 / 837P fields. |
| 8 | **Acknowledgement and adjudication** | Clearinghouse, payer | 999 / 277CA acknowledgement or rejection; adjudication checks eligibility, edits, medical necessity and authorization; status via 276/277 [18]. | Mock payer: reject / deny / acknowledge → pending → paid; retry with the same claim ID; polling. |
| 9 | **Payment** | Payer, biller | An 835 remittance pays the claim or explains adjustments with Claim Adjustment Reason Codes (CARC) [17]; the patient's copay or deductible is billed to the family. | Mock remittance with CARC codes. Patient responsibility is not modelled. |
| 10 | **Gap closes** | Plan; clinic | The plan counts the follow-up toward AAF-E from claims and other ECDS data (EHR, HIE) [1, 3]. **So a rejected or missing claim can leave the plan's gap open even though the care happened.** | **Guardian** closes the clinical gap on the approved note with a confirmed asthma diagnosis, and stores the claim status in a separate field. |

The key coupling: the clinical follow-up, the measure numerator and the payment are three different facts. A visit can happen and still not count (urgent care, day 31, no asthma diagnosis), and it can count clinically while the claim is still pending. Our data model keeps them in separate fields for that reason.

## 2. The quality measure that applies

**Measure: Follow-Up After Acute and Urgent Care Visits for Asthma (AAF-E)**, NCQA HEDIS, **measurement year 2026**, reported through ECDS [1, 2, 3].

| Element | Rule (MY2026) | Source | Prototype |
|---|---|---|---|
| Status | New in HEDIS MY2026 (published 1 Aug 2025). Asthma Medication Ratio (AMR) is retired for MY2026. | [1, 2] | AAF-E only; AMR not used. |
| Denominator event | ED visit, urgent care visit, or acute inpatient / observation discharge with asthma | [3] | Episode classes: emergency, urgent care, inpatient. |
| Event window | Episodes 1 Jan – 1 Dec of the measurement year, so the 30-day window fits in the year | [4] | `event_window` in `config/measure_aaf_e.yaml` |
| Age | 5–64; strata 5–11, 12–17, 18–50, 51–64 | [3, 4] (strata from the public draft; final spec is paid) | Age on episode date; demo child 8 → stratum 5–11. Case v13 (age 4) is NOT_ELIGIBLE but still gets clinical follow-up. |
| Numerator | Outpatient follow-up **with an asthma diagnosis** within 30 days (day of the event does not count). Added after public comment. | [1, 3] | Follow-up classes ambulatory / outpatient / wellness / virtual, confirmed J45 code on the approved note. Cases v07 (day 30), v10 (day 31), v11 (only a cold assessed). |
| Urgent care | Counts as an event, **not** as the follow-up | [1, 3] | Urgent care (POS 20) never closes the measure. Case v12. |
| Exclusions | Cystic fibrosis kept; emphysema and acute respiratory failure dropped after comment; usual HEDIS exclusions (hospice, death) | [1, 4] | Cystic fibrosis, hospice, death in year. |
| Continuous enrollment | Enrolled from the event through the follow-up window | [4, 6] | Back-to-back coverage merged; case v14 (coverage ends on day 8). |

**By program, for this measurement year:**
- **Exchange (ACA Marketplace), CMS Quality Rating System:** AAF-E is in the QRS measure set from the **2027 ratings year (MY2026)**, but CMS will not score it before the 2028 ratings year. AMR is removed from QRS [5, 6]. *[verify: page number of the scoring statement in [5]]*
- **Medicaid / CHIP Child Core Set:** AMR-CH removed from the 2027 Child Core Set; AAF-E is **not** in it. The 2028 review workgroup recommended adding AAF-E; CMS decides [7].
- **Commercial and Medicaid health plans** report it under HEDIS MY2026 [1, 3].

**Clinical guidance vs. the measure window.** The measure allows 30 days, but the NHLBI asthma guideline (EPR-3) recommends referral to follow-up care within **1–4 weeks** after an ED visit [14], and NQF measure 3668 uses **14 days** [15]. The 30-day window is a reporting rule, not clinical advice. Guardian therefore stores two dates: the measure deadline (episode + 30 days) and a clinic target, set to 7 days in the demo and labelled a mock clinic protocol.

## 3. Billing and payer rules that can stop or change the claim

| Rule | Effect on the claim | Source | How the prototype handles it | Eval case |
|---|---|---|---|---|
| **Uncertain diagnoses are not coded** in outpatient care ("suspected", "rule out"); code symptoms or confirmed conditions instead | A suspected pneumonia (J18.9) on the claim is a coding error | ICD-10-CM Guidelines Section IV.H [8] | Suspected diagnoses never reach the packet (R05). | v16 |
| **Exacerbation vs. uncomplicated asthma** (J45.x1 vs J45.x9); status asthmaticus is a separate code | Wrong fourth/fifth character changes the claim | ICD-10-CM Guidelines I.C.10.a; tabular J45 [8] | A resolved exacerbation is coded J45.909 (ASSUMPTIONS B4). | v04, v07, v10, v14 |
| **Code set by date of service:** ICD-10-CM changes every 1 October (FY2026 → FY2027 on 1 Oct 2026) | A code valid on one date can be invalid on another | CDC/NCHS FY2026 and FY2027 files [8, 9] | Code table has `valid_from`; R04 blocks codes outside the table or date. | v04 (2 Nov 2026) |
| **Diagnosis only from the clinician** | A diagnosis taken from the parent's words or a mislabelled line is not documentation | ICD-10-CM Guidelines Section I.A.19 (code assignment is based on the provider's diagnostic statement) [8] | Diagnosis must cite a clinician-labelled segment; otherwise blocked. | v19, v20 |
| **Transitional care management (99495/99496) needs a discharge from a qualifying setting**: inpatient acute care, inpatient psychiatric, inpatient rehabilitation, long-term care hospital, skilled nursing facility, hospital outpatient observation or partial hospitalization, or community mental health center partial hospitalization. An ED visit is not on the list. | TCM billed after an ED-only visit is denied | CMS MLN908628 [10] | R07 blocks TCM when the episode was ED or urgent care. | v09 |
| **Modifier 25** on an office visit billed on the same day as a procedure (e.g. 94664 inhaler teaching) | Without it the E/M is bundled into the procedure and not paid | NCCI Policy Manual for Medicare Services, Chapter XI [11]; commercial payers commonly adopt NCCI | R08. 94664 only when a demonstration is documented, not for the bare word "spacer". | v01, v02 |
| **Telehealth place of service** (02 / 10) and the payer's telehealth modifier | Wrong POS or missing modifier → denial or wrong payment | CMS POS code set [12]; payer policy | R09 (modifier 95 per mock payer); a video visit cannot document a lung exam. | v15 |
| **Required claim fields** and **diagnosis pointers** (CMS-1500 box 21 / 24E; 837P HI and SV107) | Missing fields → front-end rejection | Medicare Claims Processing Manual Ch. 26 [13]; MLN006976 [19] | R01, R10. | v19 (no code → R01, R10) |
| **NPI** valid check digit for rendering and billing provider | Rejection | 45 CFR 162.406; NPI check digit (Luhn, prefix 80840) [18] | R02. | all |
| **Eligibility on the date of service** | Denial (e.g. CARC 27, expenses after coverage ended) | 270/271 [18]; CARC list [17] | R03; Guardian also marks the measure NOT_ELIGIBLE. | v14 |
| **Visit level chosen by the clinician** (MDM or time) | Up-coding risk if software chooses the level | AMA CPT E/M guidelines | The system never chooses it; R13 blocks if not clinician-chosen. | all |
| **Timely filing** | Late claims denied (Medicare: 12 months [20]; commercial/QHP: set by contract) | Payer contract | R11 with mock 180-day limit. | — |
| **Prior authorization** | Denial if required and missing | Payer policy | R12; none required for an office follow-up in the mock plan. | — |
| **Exchange premium grace period:** an enrollee with advance premium tax credits who stops paying gets a 3-month grace period; the issuer pays claims in month 1 and **may pend claims in months 2–3**; if premiums are not paid, coverage ends after month 1 | A correct claim can sit pending, then be denied | 45 CFR 156.270(d) [21] *[verify wording]* | **Not modelled.** A pending claim does not hold the clinical gap open (case v06), but the grace-period reason is not represented. | — |
| **Duplicate claims and retries** | A resubmission without the same control number can create a second claim | HIPAA 837 / payer practice | Retry with the same claim ID; payer returns the first response; safety gate in the eval. | v05 |

Rules we found that the brief does not mention: AAF-E replacing AMR, the asthma-diagnosis requirement on the follow-up, urgent care not counting, the date-of-service code set, TCM eligibility, modifier 25, the telehealth POS split, the ADT notification rule, and the Exchange grace period.

## 4. Assumptions (summary)

The full list, with reasons and what would change each one, is in `ASSUMPTIONS.md`.

| ID | Assumption |
|---|---|
| A1 | One mock ACA Marketplace (Exchange) plan; the child is a dependent. Chosen because the CMS QRS spec is free and citable. Medicaid is the more common payer for children and the most likely next profile. |
| A2 | No state-specific rules (Medicaid policy, telehealth parity, prompt pay). |
| A3 | The clinician approves note and claim content in one step, bound to a SHA-256 hash; in the demo it is labelled SIMULATED. |
| A5 | Internal JSON claim packet mapped to CMS-1500 / 837P fields; not an X12 transaction; no clearinghouse. |
| B1 | Final AAF-E age strata and product lines are assumed unchanged from NCQA's public draft (the final spec is paid). |
| B3 | Clinical follow-up target (mock 7 days) is separate from the 30-day measure deadline. |
| B6 | NCQA value sets are licensed; mock value sets are used and labelled. |
| B7 | All payer values (fees, timely filing, telehealth modifier) are mock values, not any real payer's. |

## 5. Open questions

1. Which payers do Independence OS clinics mostly bill for pediatric asthma? If Medicaid managed care: EPSDT, Medicaid NCCI edits and state rules would be added (A1).
2. Who finalizes codes in your product: the clinician in Scribe, or a coder in RCM? (A3)
3. Should Guardian track every post-ED asthma follow-up, or only measure-eligible ones? We track both and close the measure only on measure evidence.
4. Do clinics set their own follow-up target after an ED visit (between the guideline's 1–4 weeks and the measure's 30 days)?
5. In production, does Guardian learn about ED visits from hospital ADT notifications, plan gap lists, or both? This decides how fast the gap opens.
6. At the RCM boundary: X12 837P through a clearinghouse, or FHIR Claim?
7. How should a claim pended for an Exchange grace period be shown to the clinic and to Guardian?
8. Does Independence OS hold the licensed HEDIS MY2026 specification and value sets (final product lines, strata, codes)?

## 6. Sources

Quality measure
1. NCQA, *HEDIS MY 2026 Post-Public Comment Summary Report*, Tables 1 and 3. https://wpcdn.ncqa.org/www-prod/HEDIS-Public-Comment-Summary-Report.pdf
2. NCQA, *HEDIS MY 2026: What's New, What's Changed, What's Retired* (1 Aug 2025). https://www.ncqa.org/blog/hedis-my-2026-whats-new-whats-changed-whats-retired/
3. NCQA, *Follow-Up After Acute and Urgent Care Visits for Asthma (AAF-E)* measure page. https://www.ncqa.org/report-cards/health-plans/state-of-health-care-quality-report/follow-up-after-acute-and-urgent-care-visits-for-asthma-aaf-e/
4. NCQA, public-comment draft for AMR retirement and AAF-E, pp. 11–14. https://wpcdn.ncqa.org/www-prod/02.-Asthma.pdf
5. CMS, *Final 2026 Call Letter for the Quality Rating System*. https://www.cms.gov/files/document/final-2026-call-letter-quality-rating-system-qrs-qualified-health-plan-qhp-enrollee-experience.pdf
6. CMS, *2027 QRS Measure Technical Specifications*. https://www.cms.gov/files/document/2027qrsmeasuretechnicalspecifications.pdf
7. Mathematica for CMS, *2028 Child and Adult Core Sets Annual Review: Final Report* (June 2026), pp. xi, 13–14. https://www.mathematica.org/-/media/internet/features/2026/child-and-adult-core-set/2028coresetreview-finalreport.pdf

Coding and billing
8. CDC/NCHS, *ICD-10-CM Official Guidelines for Coding and Reporting FY2026* (Sections I.A.19, I.C.10, IV.H). https://ftp.cdc.gov/pub/health_statistics/nchs/publications/ICD10CM/2026/ICD-10-CM-October-2025-Guidelines.pdf
9. CDC/NCHS, *ICD-10-CM Official Guidelines FY2027* (effective 1 Oct 2026). https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM/2027/ICD-10-CM-October-1-2026-FY27-Guidelines.pdf
10. CMS MLN, *Transitional Care Management Services* (MLN908628). https://www.cms.gov/files/document/mln908628-transitional-care-management-services.pdf (August 2025 edition also at https://www.hhs.gov/guidance/sites/default/files/hhs-guidance-documents/CMS/mln908628_08_2025_transitional_care_management_final.pdf)
11. CMS, *NCCI Policy Manual for Medicare Services* (rev. 1 Jan 2026), Chapter XI (Medicine, including evaluation and management), modifier 25. https://www.cms.gov/files/document/11-chapter11a-ncci-medicare-policy-manual-2026-final.pdf
12. CMS, *Place of Service Code Set*. https://www.cms.gov/medicare/coding/place-of-service-codes/place_of_service_code_set.html
13. CMS, *Medicare Claims Processing Manual*, Pub. 100-04, Chapter 26 (Form CMS-1500). https://www.hhs.gov/guidance/sites/default/files/hhs-guidance-documents/CMS/clm104c26.pdf

Clinical guidance
14. NHLBI, *Expert Panel Report 3: Guidelines for the Diagnosis and Management of Asthma* (2007), Section 5 (exacerbations; ED discharge and follow-up within 1–4 weeks).
15. NQF, Measure 3668 worksheet (follow-up within 14 days after asthma ED visit). https://www.qualityforum.org/Projects/n-r/Primary_Care_and_Chronic_Illness/Measure_Worksheet_-_3668.aspx

Interoperability, transactions and payer rules
16. 42 CFR 482.24(d), hospital electronic patient event notifications; CMS FAQ. https://www.ecfr.gov/current/title-42/chapter-IV/subchapter-G/part-482/subpart-C/section-482.24 ; https://www.cms.gov/priorities/burden-reduction/overview/interoperability/frequently-asked-questions/admission-discharge-transfer-patient-event-notification-conditions-participation-cop-42-cfr-482-24d
17. X12, *Claim Adjustment Reason Codes*. https://x12.org/codes/claim-adjustment-reason-codes
18. 45 CFR Part 162: HIPAA transaction standards (837, 270/271, 276/277, 835) and the NPI (§162.406). https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-C/part-162
19. CMS MLN, *Medicare Billing: CMS-1500 and 837P* (MLN006976). https://cms.gov/files/document/mln006976-medicare-billing-cms-1500-837p.pdf
20. 42 CFR 424.44, time limits for filing Medicare claims.
21. 45 CFR 156.270, termination of coverage; grace period for enrollees receiving advance premium tax credits. https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-B/part-156/subpart-E
