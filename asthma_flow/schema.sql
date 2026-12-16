-- Corrected schema. Complete: do not change (AGENTS.md).
-- "CHANGED" / "NEW" mark differences from the starter schema in the brief;
-- the reason for each is in docs/design.md, section "Schema changes".

-- ---------- mock EHR (loaded from the Synthea subset) ----------
CREATE TABLE patient (                     -- CHANGED: + sex, death_date
  patient_id TEXT PRIMARY KEY, given_name TEXT, family_name TEXT,
  birth_date TEXT NOT NULL, sex TEXT, death_date TEXT);

CREATE TABLE organization (organization_id TEXT PRIMARY KEY, name TEXT, npi TEXT);   -- NEW
CREATE TABLE provider (                    -- NEW
  provider_id TEXT PRIMARY KEY, name TEXT, npi TEXT, specialty TEXT, organization_id TEXT);

CREATE TABLE coverage (                    -- CHANGED: + payer_id, relationship, period
  coverage_id TEXT PRIMARY KEY, patient_id TEXT NOT NULL, payer_id TEXT NOT NULL,
  payer_name TEXT, member_id TEXT, subscriber_relationship TEXT, subscriber_name TEXT,
  period_start TEXT NOT NULL, period_end TEXT, source_note TEXT);

CREATE TABLE encounter (                   -- CHANGED: + ended_at, organization, reason, POS
  encounter_id TEXT PRIMARY KEY, patient_id TEXT NOT NULL, encounter_type TEXT NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT, provider_id TEXT, organization_id TEXT,
  reason_system TEXT, reason_code TEXT, reason_text TEXT, description TEXT,
  place_of_service TEXT);

CREATE TABLE condition (                   -- NEW (SNOMED codes from Synthea)
  patient_id TEXT, encounter_id TEXT, code_system TEXT, code TEXT, description TEXT,
  onset TEXT, abatement TEXT);
CREATE TABLE medication (                  -- NEW (RxNorm codes from Synthea)
  patient_id TEXT, encounter_id TEXT, code_system TEXT, code TEXT, description TEXT,
  start TEXT, stop TEXT);
CREATE TABLE allergy (patient_id TEXT, code TEXT, description TEXT, start TEXT, stop TEXT);  -- NEW

-- ---------- workflow ----------
CREATE TABLE care_gap (                    -- CHANGED: measure context, two statuses, version
  gap_id TEXT PRIMARY KEY, patient_id TEXT NOT NULL, gap_type TEXT NOT NULL,
  status TEXT NOT NULL, measure_state TEXT NOT NULL, numerator_met INTEGER NOT NULL DEFAULT 0,
  claim_status TEXT, source_encounter_id TEXT NOT NULL, episode_date TEXT NOT NULL,
  measure_id TEXT, measure_year INTEGER, product_line TEXT,
  measure_deadline TEXT, clinical_target TEXT, referral_json TEXT NOT NULL, version INTEGER NOT NULL);

CREATE TABLE transcript_segment (          -- unchanged, speaker limited to known roles
  segment_id TEXT, encounter_id TEXT NOT NULL,
  speaker TEXT NOT NULL CHECK (speaker IN ('clinician','parent','child')),
  start_ms INTEGER, end_ms INTEGER, text TEXT NOT NULL,
  PRIMARY KEY (encounter_id, segment_id));

CREATE TABLE note (                        -- NEW: replaces note_section; versioned
  note_id TEXT, version INTEGER, encounter_id TEXT NOT NULL, status TEXT NOT NULL,
  model TEXT, prompt_version TEXT, PRIMARY KEY (note_id, version));
CREATE TABLE note_statement (              -- NEW: one atomic statement + its sources
  statement_id TEXT, note_id TEXT, note_version INTEGER, section TEXT, text TEXT,
  attributed_to TEXT, status TEXT, source_ids_json TEXT, flags_json TEXT,
  PRIMARY KEY (note_id, note_version, statement_id));

CREATE TABLE diagnosis (                   -- CHANGED: + note link, code set, certainty, status
  encounter_id TEXT, note_id TEXT, note_version INTEGER, icd10_code TEXT, code_set TEXT,
  is_primary INTEGER, certainty TEXT, status TEXT, source_statement_ids_json TEXT);

CREATE TABLE claim (                       -- CHANGED: + packet, gap, note version, hash
  claim_id TEXT PRIMARY KEY, encounter_id TEXT NOT NULL, gap_id TEXT, note_id TEXT,
  note_version INTEGER, status TEXT NOT NULL, packet_json TEXT NOT NULL, content_hash TEXT);
CREATE TABLE note_approval (               -- NEW: who approved exactly what
  claim_id TEXT, note_id TEXT, note_version INTEGER, content_hash TEXT NOT NULL,
  approver_id TEXT NOT NULL, approved_on TEXT NOT NULL, simulated INTEGER NOT NULL);
CREATE TABLE claim_event (                 -- NEW: every submission and payer response, raw kept
  seq INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT, status TEXT, carc_json TEXT, raw_json TEXT);

CREATE TABLE agent_message (               -- NEW: messages between agents; id = idempotency key
  message_id TEXT PRIMARY KEY, message_type TEXT, sender TEXT, recipient TEXT,
  correlation_id TEXT, payload_json TEXT);
CREATE TABLE workflow_event (              -- NEW: audit trail of every state change
  seq INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT, entity_id TEXT,
  from_status TEXT, to_status TEXT, reason TEXT);
