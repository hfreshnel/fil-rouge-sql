-- RIVEO 11.14 : tables additives, aucune suppression.
-- Transaction et verrou gerees par le programme Python.
CREATE TABLE IF NOT EXISTS realtime.aggregation_archives (
    transformation_version text NOT NULL,
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    source text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    first_collected_at timestamptz NOT NULL,
    positions bigint NOT NULL CHECK (positions >= 0),
    courses bigint NOT NULL CHECK (courses >= 0),
    passages bigint NOT NULL CHECK (passages >= 0),
    aggregated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (transformation_version,gtfs_version,source,sha256)
);

-- Volumes d'observations publiees, pas de voyageurs ni de passages effectifs.
-- Une cle horaire peut recevoir les contributions de multiples archives.
CREATE TABLE IF NOT EXISTS realtime.hourly_metrics (
    transformation_version text NOT NULL,
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    source text NOT NULL,
    hour_utc timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('position','course','passage')),
    mode_transport text,
    route_id text,
    stop_id text,
    observations bigint NOT NULL CHECK (observations > 0),
    deleted_count bigint NOT NULL CHECK (deleted_count >= 0),
    trip_exact_count bigint NOT NULL CHECK (trip_exact_count >= 0),
    passage_exact_count bigint NOT NULL CHECK (passage_exact_count >= 0),
    coordinate_valid_count bigint NOT NULL CHECK (coordinate_valid_count >= 0),
    trip_delay_count bigint NOT NULL CHECK (trip_delay_count >= 0),
    trip_delay_sum bigint NOT NULL,
    arrival_delay_count bigint NOT NULL CHECK (arrival_delay_count >= 0),
    arrival_delay_sum bigint NOT NULL,
    departure_delay_count bigint NOT NULL CHECK (departure_delay_count >= 0),
    departure_delay_sum bigint NOT NULL,
    UNIQUE NULLS NOT DISTINCT
      (transformation_version,gtfs_version,source,hour_utc,kind,mode_transport,route_id,stop_id),
    CHECK (deleted_count <= observations),
    CHECK (trip_exact_count <= observations - deleted_count),
    CHECK (passage_exact_count <= trip_exact_count),
    CHECK (coordinate_valid_count <= observations - deleted_count),
    CHECK (trip_delay_count <= observations - deleted_count),
    CHECK (arrival_delay_count <= observations - deleted_count),
    CHECK (departure_delay_count <= observations - deleted_count)
);
CREATE INDEX IF NOT EXISTS rt_hourly_metrics_hour_idx ON realtime.hourly_metrics(hour_utc);

CREATE OR REPLACE VIEW realtime.v_hourly_metrics AS
SELECT transformation_version,gtfs_version,source,hour_utc,kind,mode_transport,route_id,stop_id,
       observations,deleted_count,trip_exact_count,passage_exact_count,coordinate_valid_count,
       trip_delay_count,trip_delay_sum,
       arrival_delay_count,arrival_delay_sum,
       departure_delay_count,departure_delay_sum,
       round(trip_delay_sum::numeric / NULLIF(trip_delay_count,0),2) AS mean_trip_delay_s,
       round(arrival_delay_sum::numeric / NULLIF(arrival_delay_count,0),2) AS mean_arrival_delay_s,
       round(departure_delay_sum::numeric / NULLIF(departure_delay_count,0),2) AS mean_departure_delay_s,
       'official_realtime_aggregate'::text AS data_nature
FROM realtime.hourly_metrics;
