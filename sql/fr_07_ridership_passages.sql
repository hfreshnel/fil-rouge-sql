-- RIVEO : stockage compact, distinct du calendrier et des comptages réels.
CREATE TABLE IF NOT EXISTS simulation.ridership_datasets (
    dataset_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    simulation_id bigint NOT NULL,
    gtfs_version text NOT NULL,
    period daterange NOT NULL,
    manifest_sha256 text NOT NULL UNIQUE,
    manifest jsonb NOT NULL CHECK (manifest->>'data_nature' = 'synthetic_ridership'),
    FOREIGN KEY (simulation_id, gtfs_version, period)
      REFERENCES simulation.runs (simulation_id, gtfs_version, period)
);
CREATE TABLE IF NOT EXISTS simulation.passage_templates (
    dataset_id bigint NOT NULL REFERENCES simulation.ridership_datasets,
    template_id integer NOT NULL CHECK (template_id BETWEEN 0 AND 999999999),
    gtfs_version text NOT NULL,
    trip_id text NOT NULL,
    stop_sequence integer NOT NULL,
    PRIMARY KEY (dataset_id, template_id),
    UNIQUE (dataset_id, trip_id, stop_sequence),
    FOREIGN KEY (gtfs_version, trip_id, stop_sequence) REFERENCES transport.stop_times
);
CREATE TABLE IF NOT EXISTS simulation.ridership_passages (
    dataset_id bigint NOT NULL,
    service_date date NOT NULL,
    template_id integer NOT NULL,
    modele_id text NOT NULL REFERENCES simulation.vehicle_models,
    nb_montees smallint NOT NULL CHECK (nb_montees BETWEEN 0 AND 500),
    PRIMARY KEY (dataset_id, service_date, template_id),
    FOREIGN KEY (dataset_id, template_id) REFERENCES simulation.passage_templates
) PARTITION BY RANGE (service_date);
CREATE OR REPLACE VIEW analytics.v_ridership_passages AS
SELECT d.dataset_id, d.simulation_id,
       ((p.service_date - DATE '0001-01-01' + 1)::bigint * 1000000000 + p.template_id) AS passage_id,
       p.service_date AS date, s.departure_time AS heure, t.trip_id, t.route_id, s.stop_id,
       s.stop_sequence, upper(r.mode) AS mode_transport, v.modele_vehicule,
       v.capacite_vehicule, p.nb_montees,
       transport.service_instant(p.service_date, s.departure_seconds) AS ts,
       'synthetic_ridership'::text AS data_nature
FROM simulation.ridership_passages p
JOIN simulation.ridership_datasets d USING (dataset_id)
JOIN simulation.passage_templates k USING (dataset_id, template_id)
JOIN transport.stop_times s ON (s.gtfs_version,s.trip_id,s.stop_sequence)=(k.gtfs_version,k.trip_id,k.stop_sequence)
JOIN transport.trips t ON (t.gtfs_version,t.trip_id)=(s.gtfs_version,s.trip_id)
JOIN transport.routes r ON (r.gtfs_version,r.route_id)=(t.gtfs_version,t.route_id)
JOIN simulation.vehicle_models v USING (modele_id);
COMMENT ON TABLE simulation.ridership_passages IS 'Montées synthétiques; les 11 champs originaux sont restitués par analytics.v_ridership_passages. Ne pas confondre avec des comptages réels.';
