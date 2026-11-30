-- Phase 6.1 Calculator data (build guide Phase 6, docs/calculator_build_notes.md). Additive only.
-- Rollback:  DROP SCHEMA pricing CASCADE; DROP SCHEMA policy CASCADE;
--            DROP TABLE fda.ndc_package, fda.ndc_product; DROP VIEW fda.latest_ndc_package, fda.latest_ndc_product;
-- Sources (one row each in pricing.release; the file hash makes reloading the same file a no-op):
--   cms_payment_limit  CMS Medicare Part B payment allowance limits, quarterly (section 508 CSV)
--   cms_asp_crosswalk  CMS ASP NDC-HCPCS crosswalk, same quarter (section 508 CSV)
--   nadac              CMS/Medicaid NADAC; only the latest weekly "As of Date" in the file is kept
--   fda_ndc            FDA NDC Directory text files (product.txt, package.txt)
-- Prices are benchmarks, never acquisition cost: Part B limits are what Medicare pays (ASP + 6%, or the biosimilar
-- rule ASP + 8% of the reference ASP), NADAC is a retail-pharmacy survey average per unit.

CREATE SCHEMA IF NOT EXISTS pricing;
CREATE SCHEMA IF NOT EXISTS policy;

CREATE TABLE pricing.release (
  release_id     bigserial PRIMARY KEY,
  source         text NOT NULL CHECK (source IN ('cms_payment_limit','cms_asp_crosswalk','nadac','fda_ndc')),
  label          text NOT NULL,                  -- 'October 2026' | 'NADAC as of 2026-11-18' | 'NDC 2026-11-19'
  effective_from date NOT NULL,                  -- CMS: quarter start; NADAC: as-of date; NDC: file date
  effective_to   date,                           -- CMS: quarter end; otherwise NULL
  source_file    text NOT NULL,
  file_sha256    text NOT NULL UNIQUE,
  row_counts     jsonb,
  notes          jsonb,
  loaded_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source, effective_from)
);

-- Medicare Part B payment allowance limit per HCPCS billing unit.
CREATE TABLE pricing.payment_limit (
  release_id      bigint NOT NULL REFERENCES pricing.release ON DELETE CASCADE,
  hcpcs           text   NOT NULL,               -- 'J1745', 'Q5104'
  short_desc      text,
  hcpcs_dosage    text,                          -- billing unit, e.g. '10 MG'
  payment_limit   numeric(14,4),                 -- USD per billing unit; NULL when the file gives none
  coinsurance_pct numeric(6,3),
  notes           text,                          -- e.g. '8% of reference add-on applied'
  PRIMARY KEY (release_id, hcpcs)
);

-- Which NDC packages bill under which HCPCS code, with billing units per package.
CREATE TABLE pricing.ndc_hcpcs (
  release_id     bigint NOT NULL REFERENCES pricing.release ON DELETE CASCADE,
  hcpcs          text   NOT NULL,
  short_desc     text,
  labeler        text,
  ndc_raw        text   NOT NULL,                -- as printed, 5-4-2
  ndc11          text   NOT NULL CHECK (ndc11 ~ '^\d{11}$'),
  drug_name      text,
  hcpcs_dosage   text,
  pkg_size       numeric,
  pkg_qty        numeric,
  bill_units     numeric,                        -- billing units per item
  bill_units_pkg numeric                         -- billing units per package
);
CREATE INDEX ndc_hcpcs_ndc   ON pricing.ndc_hcpcs (ndc11);
CREATE INDEX ndc_hcpcs_hcpcs ON pricing.ndc_hcpcs (release_id, hcpcs);

-- NADAC rows from the latest weekly as-of date only (an NDC missing from that week has no current rate).
CREATE TABLE pricing.nadac (
  release_id             bigint NOT NULL REFERENCES pricing.release ON DELETE CASCADE,
  ndc11                  text   NOT NULL CHECK (ndc11 ~ '^\d{11}$'),
  description            text,
  nadac_per_unit         numeric(14,5) NOT NULL,
  pricing_unit           text,                   -- EA | ML | GM (the same strength can be priced per EA or per ML)
  effective_date         date,
  pharmacy_type          text,                   -- C/I = chain/independent
  otc                    boolean,
  explanation_code       text,
  classification         text,                   -- G generic | B brand | B-BIO biologic brand ...
  generic_nadac_per_unit numeric(14,5),
  generic_effective_date date,
  as_of_date             date NOT NULL,
  PRIMARY KEY (release_id, ndc11)
);
CREATE INDEX nadac_ndc ON pricing.nadac (ndc11);

-- FDA NDC Directory: product (one per product NDC and SPL) and package (one per 10-digit package NDC).
CREATE TABLE fda.ndc_product (
  release_id          bigint NOT NULL REFERENCES pricing.release ON DELETE CASCADE,
  product_id          text NOT NULL,
  product_ndc         text NOT NULL,
  product_type        text,
  proprietary_name    text,
  proprietary_suffix  text,
  nonproprietary_name text,
  dosage_form         text,
  route               text,
  start_marketing     date,
  end_marketing       date,
  marketing_category  text,                      -- BLA | NDA | ANDA | NDA AUTHORIZED GENERIC | ...
  application_number  text,                      -- as printed: 'BLA761024'
  appl_prefix         text,                      -- BLA | NDA | ANDA | NULL
  appl_no             text,                      -- 6 digits with leading zeros, matching pb bla_number / ob appl_no
  labeler             text,
  substance           text,
  strength            text,
  strength_unit       text,
  exclude_flag        text,
  PRIMARY KEY (release_id, product_id)
);
CREATE INDEX ndc_product_appl ON fda.ndc_product (appl_prefix, appl_no);

CREATE TABLE fda.ndc_package (
  release_id       bigint NOT NULL REFERENCES pricing.release ON DELETE CASCADE,
  product_id       text NOT NULL,
  product_ndc      text NOT NULL,
  package_ndc      text NOT NULL,                -- as printed: 4-4-2, 5-3-2 or 5-4-1
  ndc11            text NOT NULL CHECK (ndc11 ~ '^\d{11}$'),
  description      text,
  start_marketing  date,
  end_marketing    date,
  exclude_flag     text,
  sample_package   boolean,
  PRIMARY KEY (release_id, product_id, package_ndc)
);
CREATE INDEX ndc_package_ndc11 ON fda.ndc_package (ndc11);

-- State substitution rules. Rows are drafted from the statutes (6.3) and used only once the author approves them.
CREATE TABLE policy.state_substitution (
  state                char(2) NOT NULL,
  applies_to           text NOT NULL CHECK (applies_to IN ('interchangeable_biologic','ab_rated_generic')),
  substitution         text NOT NULL CHECK (substitution IN ('permitted','mandatory','not_permitted')),
  prescriber_can_block boolean,
  block_method         text,                     -- e.g. 'brand medically necessary' written on the prescription
  patient_notice       text,
  patient_can_refuse   boolean,
  prescriber_notice    text,                     -- biologics: who must be told, how, and when
  notice_days          int,
  record_keeping       text,
  statute_citation     text NOT NULL,
  source_url           text,
  as_of                date NOT NULL,            -- date the statute text was read
  notes                text,
  status               text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','rejected')),
  reviewed_by          text,
  reviewed_at          timestamptz,
  PRIMARY KEY (state, applies_to)
);

-- Latest release per source, and per-source "latest" views the Calculator reads.
CREATE VIEW pricing.latest_release AS
  SELECT DISTINCT ON (source) * FROM pricing.release ORDER BY source, effective_from DESC, loaded_at DESC;

CREATE VIEW pricing.latest_payment_limit AS
  SELECT p.*, r.label AS quarter, r.effective_from, r.effective_to
  FROM pricing.payment_limit p JOIN pricing.latest_release r USING (release_id);

CREATE VIEW pricing.latest_ndc_hcpcs AS
  SELECT x.* FROM pricing.ndc_hcpcs x JOIN pricing.latest_release r USING (release_id);

CREATE VIEW pricing.latest_nadac AS
  SELECT n.* FROM pricing.nadac n JOIN pricing.latest_release r USING (release_id);

CREATE VIEW fda.latest_ndc_product AS
  SELECT p.* FROM fda.ndc_product p JOIN pricing.latest_release r USING (release_id);

CREATE VIEW fda.latest_ndc_package AS
  SELECT k.* FROM fda.ndc_package k JOIN pricing.latest_release r USING (release_id);

-- Every package NDC linked to its application and, through the latest Purple / Orange Book, to a drug family.
-- Family keys follow fda.drug_names: a 351(k) product belongs to its reference product's family.
CREATE VIEW pricing.ndc_family AS
  SELECT k.ndc11, k.package_ndc, k.description AS package_description, k.end_marketing AS package_end,
         p.product_ndc, p.proprietary_name, p.nonproprietary_name, p.dosage_form, p.labeler,
         p.marketing_category, p.application_number, p.appl_prefix, p.appl_no,
         coalesce(pb.family_key, ob.family_key) AS family_key,
         CASE WHEN pb.family_key IS NOT NULL THEN 'biologic'
              WHEN ob.family_key IS NOT NULL THEN 'small_molecule' END AS path,
         pb.license_type, pb.pb_name, ob.trade_name AS ob_trade_name, ob.appl_type AS ob_appl_type
  FROM fda.latest_ndc_package k
  JOIN fda.latest_ndc_product p USING (release_id, product_id)
  LEFT JOIN LATERAL (
    SELECT b.license_type, b.proprietary_name AS pb_name,
           CASE WHEN b.license_type LIKE '351(k)%' AND b.ref_product_proper_name IS NOT NULL
                THEN fda.norm_name(b.ref_product_proper_name) ELSE fda.norm_name(b.proper_name) END AS family_key
    FROM fda.latest_pb b
    WHERE p.appl_prefix = 'BLA' AND b.bla_number = p.appl_no
    ORDER BY b.license_type LIMIT 1) pb ON true
  LEFT JOIN LATERAL (
    SELECT o.trade_name, o.appl_type, fda.ingredient_family(o.ingredient) AS family_key
    FROM fda.latest_ob o
    WHERE o.appl_no = p.appl_no
      AND ((p.appl_prefix = 'NDA' AND o.appl_type = 'N') OR (p.appl_prefix = 'ANDA' AND o.appl_type = 'A'))
    ORDER BY o.product_no LIMIT 1) ob ON true;

-- Part B: HCPCS code -> payment limit -> NDC packages -> family. One row per (HCPCS, NDC).
CREATE VIEW pricing.hcpcs_family AS
  SELECT l.hcpcs, l.short_desc, l.hcpcs_dosage, l.payment_limit, l.notes AS limit_notes, l.quarter,
         l.effective_from, l.effective_to,
         x.ndc11, x.drug_name, x.labeler, x.bill_units_pkg,
         f.family_key, f.path, f.license_type, f.pb_name, f.appl_prefix, f.appl_no
  FROM pricing.latest_payment_limit l
  JOIN pricing.latest_ndc_hcpcs x ON x.hcpcs = l.hcpcs
  LEFT JOIN pricing.ndc_family f ON f.ndc11 = x.ndc11;
