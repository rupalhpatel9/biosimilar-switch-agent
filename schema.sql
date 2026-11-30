-- Orange Book + Purple Book schema (PostgreSQL 12+; generated columns need 12).
-- Not yet run against a live database.
--
-- SOURCE FILES (profiled before this schema was written)
--   Orange Book  : EOBZIP_2026_10/{products,patent,exclusivity}.txt
--                  '~' delimited, CRLF, ASCII, header row, NO quote characters (parse with quoting disabled).
--                  products 48,990 rows | patent 22,599 | exclusivity 2,462. No orphan patents/exclusivities.
--                  The files carry no date, so the release month comes from the folder name (2026_10).
--   Purple Book  : 21 monthly CSVs, Jan 2025 - Oct 2026 (July 2025 is missing).
--                  Release month comes from the title in line 1 ("... Report - April 2025"), not the filename.
--                  Each file = a short "changes" section + a full product list (~2,070-2,260 rows). Load the full
--                  list only: it is the second 'N/R/U' header block, and (bla_number, product_number) is unique in it.
--                  Encoding: 20 files UTF-8 (some with BOM), 1 file cp1252. Try utf-8-sig, fall back to cp1252.
--                  TWO COLUMN LAYOUTS:
--                    Jan 2025 - Mar 2026 (14 files): 'BLA Type', 25 columns.
--                    Apr 2026 - Oct 2026  (7 files): 'License Type' replaces 'BLA Type', plus 3 new columns:
--                      'Inter. Approval Date', 'Inter. Supplement Number', 'Patent List Provided'.
--                  The loader maps both layouts into pb_product; the 3 new columns are NULL for older months.

CREATE SCHEMA IF NOT EXISTS fda;

-- One row per loaded file. The hash makes re-loading the same file a no-op.
CREATE TABLE fda.ingest_release (
  release_id    bigserial PRIMARY KEY,
  source        text        NOT NULL CHECK (source IN ('orange_book', 'purple_book')),
  release_label text        NOT NULL,             -- 'April 2025' (Purple) or 'EOBZIP_2026_10' (Orange)
  release_month date        NOT NULL,             -- first day of the month
  source_file   text        NOT NULL,
  file_sha256   text        NOT NULL UNIQUE,
  layout        text,                             -- Purple Book: 'bla_type_v1' | 'license_type_v2'
  loaded_at     timestamptz NOT NULL DEFAULT now(),
  row_counts    jsonb,
  UNIQUE (source, release_month)
);

-- =====================================================================
-- ORANGE BOOK (small molecules: NDA / ANDA)
-- =====================================================================
CREATE TABLE fda.ob_product (
  release_id          bigint  NOT NULL REFERENCES fda.ingest_release,
  appl_type           char(1) NOT NULL CHECK (appl_type IN ('N', 'A')),   -- N = NDA, A = ANDA
  appl_no             text    NOT NULL,           -- always 6 chars, keep leading zeros
  product_no          text    NOT NULL,           -- always 3 chars
  ingredient          text    NOT NULL,
  dosage_form         text,                       -- products.txt 'DF;Route' split on the single ';'
  route               text,
  trade_name          text    NOT NULL,
  applicant           text,                       -- condensed to 20 chars by FDA
  applicant_full_name text,
  strength            text,
  te_code             text,                       -- blank -> NULL; may be a list, e.g. 'AB1,AB2,AB3,AB4'
  te_a_rated          boolean GENERATED ALWAYS AS (coalesce(te_code ~ '^A', false)) STORED,
  approval_date       date,                       -- NULL when approved before 1982
  approved_pre_1982   boolean NOT NULL DEFAULT false,   -- raw text 'Approved Prior to Jan 1, 1982' (capital P in file)
  is_rld              boolean NOT NULL DEFAULT false,   -- 'Yes'/'No'
  is_rs               boolean NOT NULL DEFAULT false,   -- 'Yes'/'No'
  product_type        text    NOT NULL CHECK (product_type IN ('RX', 'OTC', 'DISCN')),
  PRIMARY KEY (release_id, appl_type, appl_no, product_no)
);

CREATE TABLE fda.ob_patent (
  patent_id         bigserial PRIMARY KEY,
  release_id        bigint  NOT NULL,
  appl_type         char(1) NOT NULL,
  appl_no           text    NOT NULL,
  product_no        text    NOT NULL,
  patent_no_raw     text    NOT NULL,             -- as in file, e.g. '7625884', 'RE12345', '7625884*PED'
  patent_no         text    NOT NULL,             -- raw with the '*PED' suffix removed
  has_pediatric_ext boolean NOT NULL DEFAULT false,   -- raw ended in '*PED' (+6 months)
  expire_date       date    NOT NULL,
  drug_substance    boolean NOT NULL DEFAULT false,   -- flag 'Y' -> true
  drug_product      boolean NOT NULL DEFAULT false,
  use_code          text,                         -- e.g. 'U-141'; one code per row; blank -> NULL (about 37% of rows)
  delist_requested  boolean NOT NULL DEFAULT false,
  submission_date   date,                         -- blank in about 12% of rows
  FOREIGN KEY (release_id, appl_type, appl_no, product_no) REFERENCES fda.ob_product
);
-- Same patent can repeat per product with different use codes; no exact duplicates in the file.
CREATE UNIQUE INDEX ob_patent_natural_key ON fda.ob_patent
  (release_id, appl_type, appl_no, product_no, patent_no_raw, coalesce(use_code, ''));

-- Code families seen in the data: ODE-nnn, NCE, PED, I-nnn, M-nnn, NPP, NP, ODE*, PC, GAIN, CGT, D-nnn, NS, RTO, W.
-- Meanings below come from the project build guide. NULL = not yet confirmed against the Orange Book preface.
CREATE TABLE fda.ref_exclusivity_code (
  code_family  text PRIMARY KEY,
  meaning      text,
  typical_term text
);
INSERT INTO fda.ref_exclusivity_code (code_family, meaning, typical_term) VALUES
  ('NCE', 'New chemical entity',                          '5 years'),
  ('ODE', 'Orphan drug exclusivity',                      '7 years'),
  ('NP',  'New product',                                  '3 years'),
  ('I',   'New indication',                               '3 years'),
  ('D',   'New dosing regimen',                           '3 years'),
  ('PED', 'Pediatric exclusivity (extends other terms)',  '+6 months'),
  ('PC',  'Patent challenge: first-generic exclusivity',  '180 days'),
  ('M',   NULL, NULL), ('NPP', NULL, NULL), ('NS', NULL, NULL), ('GAIN', NULL, NULL),
  ('CGT', NULL, NULL), ('RTO', NULL, NULL), ('W', NULL, NULL);

CREATE TABLE fda.ob_exclusivity (
  exclusivity_id   bigserial PRIMARY KEY,
  release_id       bigint  NOT NULL,
  appl_type        char(1) NOT NULL,
  appl_no          text    NOT NULL,
  product_no       text    NOT NULL,
  exclusivity_code text    NOT NULL,
  code_family      text GENERATED ALWAYS AS (regexp_replace(exclusivity_code, '[-0-9*]+$', '')) STORED,
  exclusivity_date date    NOT NULL,
  FOREIGN KEY (release_id, appl_type, appl_no, product_no) REFERENCES fda.ob_product
);
-- No unique key on purpose: the same product can carry the same code more than once (100 such pairs in 2026_10).

-- =====================================================================
-- PURPLE BOOK (biologics: 351(a) originators, 351(k) biosimilars)
-- =====================================================================
CREATE TABLE fda.pb_product (
  release_id     bigint NOT NULL REFERENCES fda.ingest_release,
  bla_number     text   NOT NULL,                 -- keep leading zeros, e.g. '017055'
  product_number text   NOT NULL,                 -- e.g. '001'
  applicant      text,
  proprietary_name text,
  proper_name    text,                            -- includes biosimilar suffix, e.g. 'adalimumab-atto'
  license_type   text   NOT NULL,                 -- '351(a)' | '351(k) Biosimilar' | '351(k) Interchangeable'
                                                  -- (v1 files call this column 'BLA Type')
  pathway        text GENERATED ALWAYS AS
                   (CASE WHEN license_type LIKE '351(k)%' THEN '351(k)' ELSE '351(a)' END) STORED,
  is_interchangeable boolean GENERATED ALWAYS AS (license_type = '351(k) Interchangeable') STORED,
  strength       text,
  dosage_form    text,                            -- trim trailing spaces ('Injection ')
  route          text,
  presentation   text,                            -- Pre-Filled Syringe, Autoinjector, Single-Dose Vial, ...
  marketing_status text,                          -- Rx, OTC, Disc, Disc*
  licensure      text,                            -- Licensed, Voluntarily Revoked, Revoked
  approval_date  date,
  interchangeable_approval_date    date,          -- v2 only: when interchangeability was approved
  interchangeable_supplement_number text,         -- v2 only
  ref_product_proper_name      text,              -- reference product a biosimilar points to
  ref_product_proprietary_name text,
  supplement_number text,
  submission_type   text,                         -- Original | Supplement | blank
  license_number    text,
  center            text,                         -- CDER | CBER
  first_licensure_date           date,
  exclusivity_exp_date           date,
  first_interchangeable_excl_exp date,
  ref_product_excl_exp           date,
  orphan_excl_exp                date,
  patent_list_provided boolean,                   -- v2 only ('YES' -> true); NULL = column absent in that month's file
  date_notes     jsonb,                           -- raw text of unparseable values, e.g. {"first_interchangeable_excl_exp":"Date TBD"} or {"change_flag_raw":"Y"}
  change_flag    char(1),                         -- first column of the full list: N, R, U or NULL (one May 2025 row has a stray 'Y'; stored as NULL)
  PRIMARY KEY (release_id, bla_number, product_number)
);

-- =====================================================================
-- Name search indexes (Drug Resolver)
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX pb_proprietary_trgm ON fda.pb_product USING gin (lower(proprietary_name) gin_trgm_ops);
CREATE INDEX pb_proper_trgm      ON fda.pb_product USING gin (lower(proper_name)      gin_trgm_ops);
CREATE INDEX pb_ref_proper       ON fda.pb_product (lower(ref_product_proper_name));
CREATE INDEX ob_ingredient_trgm  ON fda.ob_product USING gin (lower(ingredient)  gin_trgm_ops);
CREATE INDEX ob_trade_trgm       ON fda.ob_product USING gin (lower(trade_name)  gin_trgm_ops);
CREATE INDEX ob_patent_product   ON fda.ob_patent      (release_id, appl_type, appl_no, product_no);
CREATE INDEX ob_excl_product     ON fda.ob_exclusivity (release_id, appl_type, appl_no, product_no);

-- =====================================================================
-- Views the agents query
-- =====================================================================
CREATE VIEW fda.latest_pb AS
  SELECT p.* FROM fda.pb_product p
  WHERE p.release_id = (SELECT release_id FROM fda.ingest_release
                        WHERE source = 'purple_book' ORDER BY release_month DESC LIMIT 1);

CREATE VIEW fda.latest_ob AS
  SELECT p.* FROM fda.ob_product p
  WHERE p.release_id = (SELECT release_id FROM fda.ingest_release
                        WHERE source = 'orange_book' ORDER BY release_month DESC LIMIT 1);

-- First loaded month in which each product showed as interchangeable. Only covers loaded snapshots (Jan 2025 on).
-- interchangeable_approval_date is only filled from Apr 2026 files on, so it is the better designation date.
CREATE VIEW fda.pb_interchangeable_first_seen AS
  SELECT p.bla_number, p.proprietary_name, p.proper_name,
         min(r.release_month)                 AS first_seen_interchangeable,
         min(p.interchangeable_approval_date) AS interchangeable_approval_date   -- earliest across presentations
  FROM fda.pb_product p JOIN fda.ingest_release r USING (release_id)
  WHERE p.is_interchangeable
  GROUP BY p.bla_number, p.proprietary_name, p.proper_name;
