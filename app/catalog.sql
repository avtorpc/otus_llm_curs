CREATE SCHEMA IF NOT EXISTS api;

CREATE TABLE IF NOT EXISTS api.catalog_import_job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    locale text NOT NULL DEFAULT 'ru',
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    events jsonb NOT NULL DEFAULT '[]',
    summary jsonb,
    error text
);

CREATE UNIQUE INDEX IF NOT EXISTS catalog_one_unfinished_import
    ON api.catalog_import_job (locale) WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS api.value_catalog (
    locale text PRIMARY KEY,
    catalog_table_name text NOT NULL,
    job_id bigint NOT NULL REFERENCES api.catalog_import_job (id),
    activated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api.catalog_template (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    razdel_id text NOT NULL UNIQUE,
    razdel_name text NOT NULL,
    razdel_parent text,
    type text NOT NULL CHECK (type IN ('r', 'p', 't')),
    active boolean NOT NULL,
    img_url text NOT NULL,
    title text,
    description text,
    keywords text,
    art text,
    materialo text,
    materialo_3d text,
    price numeric(10,2),
    strike_price numeric(10,2),
    type_of_product text,
    collection text,
    type_of_wood text,
    construction text,
    design text,
    selection text,
    width_metric text,
    length_metric text,
    type_of_serface text,
    type_of_coating text,
    picture text,
    color text,
    rate integer,
    url_name text,
    real_tovar boolean
);

CREATE INDEX IF NOT EXISTS catalog_template_parent_idx ON api.catalog_template (razdel_parent);
