-- Drug-name resolver support: searchable names + RxNav response cache.
-- Additive only: creates functions, one materialized view and one table in schema fda. Loaded data is untouched.
-- Rollback:
--   DROP MATERIALIZED VIEW IF EXISTS fda.drug_names;
--   DROP TABLE IF EXISTS fda.rxnav_cache;
--   DROP FUNCTION IF EXISTS fda.ingredient_family(text);
--   DROP FUNCTION IF EXISTS fda.norm_name(text);
-- Refresh after every new load:  REFRESH MATERIALIZED VIEW fda.drug_names;   (the loaders do this automatically)

-- Same normalization is applied to user input in switchagent/normalize.py.
CREATE OR REPLACE FUNCTION fda.norm_name(t text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT btrim(regexp_replace(lower(regexp_replace(coalesce(t, ''), '[®™©]', '', 'g')), '\s+', ' ', 'g'))
$$;

-- Active moiety key for small molecules: drops salt / hydrate words ('ATORVASTATIN CALCIUM' -> 'atorvastatin').
-- Falls back to the plain name when stripping would leave nothing ('sodium chloride').
CREATE OR REPLACE FUNCTION fda.ingredient_family(t text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(nullif(
    btrim(regexp_replace(regexp_replace(
      regexp_replace(fda.norm_name(t),
        '\m(hydrochloride|dihydrochloride|hcl|sodium|disodium|trisodium|potassium|calcium|magnesium|acetate|sulfate|mesylate|maleate|citrate|phosphate|chloride|bromide|hydrobromide|fumarate|tartrate|bitartrate|succinate|tosylate|lactate|meglumine|nitrate|pamoate|besylate|tromethamine|propionate|benzoate|gluconate|malate|decanoate|iodide|monohydrate|dihydrate|anhydrous)\M',
        '', 'g'),
      '\s+', ' ', 'g'), '\s*;\s*', '; ', 'g')), ''),
    fda.norm_name(t))
$$;

-- Every searchable name in the LATEST Purple Book and Orange Book releases, with its drug-family key.
--   Biologics: a 351(k) product belongs to its reference product's family; a 351(a) product to its own proper name.
--   Small molecules: family = salt-stripped ingredient.
--   product_role: reference | alternative | molecule (the generic name of the molecule itself)
CREATE MATERIALIZED VIEW fda.drug_names AS
WITH pb AS (
  SELECT proprietary_name, proper_name, license_type,
         CASE WHEN license_type LIKE '351(k)%' AND ref_product_proper_name IS NOT NULL
              THEN fda.norm_name(ref_product_proper_name)
              ELSE fda.norm_name(proper_name) END AS family_key
  FROM fda.latest_pb
),
ob AS (
  SELECT appl_type, trade_name, ingredient, fda.ingredient_family(ingredient) AS family_key
  FROM fda.latest_ob
),
names AS (
  SELECT fda.norm_name(b) AS name_norm, 'brand'::text AS name_kind, 'purple'::text AS source, family_key,
         'biologic'::text AS path,
         CASE WHEN license_type = '351(a)' THEN 'reference' ELSE 'alternative' END AS product_role,
         btrim(b) AS display_name
  FROM pb, LATERAL regexp_split_to_table(coalesce(proprietary_name, ''), '\s*,\s*') AS b
  WHERE btrim(b) <> '' AND upper(btrim(b)) <> 'N/A'
  UNION ALL
  SELECT fda.norm_name(proper_name), 'generic', 'purple', family_key, 'biologic',
         CASE WHEN fda.norm_name(proper_name) = family_key THEN 'molecule'
              WHEN license_type = '351(a)' THEN 'reference' ELSE 'alternative' END,
         proper_name
  FROM pb WHERE btrim(coalesce(proper_name, '')) <> ''
  UNION ALL
  SELECT fda.norm_name(trade_name), 'brand', 'orange', family_key, 'small_molecule',
         CASE WHEN appl_type = 'N' THEN 'reference' ELSE 'alternative' END, trade_name
  FROM ob
  UNION ALL
  SELECT fda.norm_name(ingredient), 'generic', 'orange', family_key, 'small_molecule', 'molecule', ingredient
  FROM ob
  UNION ALL
  SELECT family_key, 'generic', 'orange', family_key, 'small_molecule', 'molecule', family_key
  FROM ob
)
SELECT DISTINCT ON (name_norm, source, family_key, name_kind, product_role)
       name_norm, name_kind, source, family_key, path, product_role, display_name
FROM names
WHERE name_norm <> ''
ORDER BY name_norm, source, family_key, name_kind, product_role, display_name;

CREATE INDEX drug_names_name ON fda.drug_names (name_norm);
CREATE INDEX drug_names_trgm ON fda.drug_names USING gin (name_norm gin_trgm_ops);

CREATE TABLE fda.rxnav_cache (
  cache_key  text PRIMARY KEY,           -- endpoint + normalized query
  response   jsonb       NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now()
);
