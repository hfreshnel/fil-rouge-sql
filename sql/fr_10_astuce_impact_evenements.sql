-- RIVEO 12.03 : stockage additionnel des analyses d'occurrences synthetiques.
-- Le rapport JSON conserve les preuves; les vues exposent des types SQL.
CREATE TABLE IF NOT EXISTS analytics.astuce_impact_runs (
    run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id bigint NOT NULL REFERENCES simulation.ridership_datasets(dataset_id),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    analysis_version text NOT NULL,
    result_sha256 text NOT NULL UNIQUE CHECK (result_sha256 ~ '^[0-9a-f]{64}$'),
    selection_sha256 text NOT NULL CHECK (selection_sha256 ~ '^[0-9a-f]{64}$'),
    source_snapshot jsonb NOT NULL,
    selection jsonb NOT NULL CHECK (jsonb_typeof(selection)='array'),
    method jsonb NOT NULL,
    event_count integer NOT NULL CHECK (event_count BETWEEN 1 AND 30),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS analytics.astuce_impact_occurrences (
    run_id bigint NOT NULL REFERENCES analytics.astuce_impact_runs(run_id),
    event_uid bigint NOT NULL,
    begin_ts timestamptz NOT NULL,
    end_ts timestamptz NOT NULL CHECK (end_ts > begin_ts),
    report jsonb NOT NULL CHECK (report->>'data_nature' = 'synthetic_ridership'
         AND report->>'statut' = 'analyse_terminee'),
    PRIMARY KEY (run_id,event_uid,begin_ts)
);

-- Un evenement peut apparaitre dans plusieurs executions : filtrer run_id.
CREATE OR REPLACE VIEW analytics.v_astuce_event_impact AS
SELECT r.run_id,r.created_at,r.dataset_id,r.gtfs_version,r.analysis_version,
       o.event_uid,o.begin_ts,o.end_ts,
       o.report->'evenement'->>'titre' AS titre,
       o.report->'evenement'->>'lieu' AS lieu,
       o.report->'evenement'->>'ville' AS ville,
       (o.report->>'rayon_m')::integer AS rayon_m,
       (o.report->>'arrets_zone')::integer AS arrets_zone,
       (o.report->>'stations_zone')::integer AS stations_zone,
       (o.report->'fenetres'->0->>'autres_occurrences')::integer AS autres_occurrences_observees,
       m.key AS mode_transport,
       (m.value->>'passages_planifies_observes')::bigint AS passages_planifies_observes,
       (m.value->>'montees_simulees_observees')::bigint AS montees_simulees_observees,
       (m.value->>'semaines_reference_valides')::integer AS semaines_reference_valides,
       (m.value->>'passages_planifies_reference')::numeric AS passages_planifies_reference,
       (m.value->>'montees_simulees_reference')::numeric AS montees_simulees_reference,
       (m.value->>'indice_montees')::numeric AS indice_montees,
       (m.value->>'variation_pct')::numeric AS variation_pct,
       (m.value->>'indice_montees_par_passage')::numeric AS indice_montees_par_passage,
       m.value->>'statut' AS statut_indice,
       o.report->>'data_nature' AS data_nature
FROM analytics.astuce_impact_occurrences o
JOIN analytics.astuce_impact_runs r USING(run_id)
CROSS JOIN LATERAL jsonb_each(o.report->'indicateurs') AS m(key,value);

CREATE OR REPLACE VIEW analytics.v_astuce_event_windows AS
SELECT r.run_id,r.dataset_id,r.gtfs_version,o.event_uid,o.begin_ts,
       (w.value->>'semaine')::integer AS semaine,
       (w.value->>'debut')::timestamptz AS debut_fenetre,
       (w.value->>'fin')::timestamptz AS fin_fenetre,
       (w.value->>'autres_occurrences')::integer AS autres_occurrences,
       w.value->>'statut' AS statut_fenetre,m.key AS mode_transport,
       (m.value->>'passages_planifies')::bigint AS passages_planifies,
       (m.value->>'montees_simulees')::bigint AS montees_simulees,
       o.report->>'data_nature' AS data_nature
FROM analytics.astuce_impact_occurrences o
JOIN analytics.astuce_impact_runs r USING(run_id)
CROSS JOIN LATERAL jsonb_array_elements(o.report->'fenetres') AS w(value)
CROSS JOIN LATERAL jsonb_each(w.value->'mesures') AS m(key,value);

COMMENT ON VIEW analytics.v_astuce_event_impact IS
 'Indices de montées simulées par occurrence; ne constituent ni comptages réels ni preuve de causalité.';
