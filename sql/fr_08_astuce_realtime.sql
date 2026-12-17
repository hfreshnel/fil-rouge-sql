-- RIVEO : migration additive. Transaction geree par le chargeur.

CREATE SCHEMA IF NOT EXISTS realtime;

CREATE TABLE IF NOT EXISTS realtime.import_batches (
    batch_id text PRIMARY KEY CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    transformation_version text NOT NULL,
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    gtfs_sha256 text NOT NULL CHECK (gtfs_sha256 ~ '^[0-9a-f]{64}$'),
    journal_date_utc date NOT NULL,
    journal_sha256 text NOT NULL CHECK (journal_sha256 ~ '^[0-9a-f]{64}$'),
    report jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS realtime.vehicle_positions (
    transformation_version text NOT NULL,
    source text NOT NULL,
    provider text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    feed_timestamp timestamptz,
    data_nature text NOT NULL CHECK (data_nature = 'official_realtime'),
    entity_index bigint NOT NULL CHECK (entity_index >= 0),
    entity_id text,
    is_deleted boolean NOT NULL,
    trip_id text,
    route_id text,
    route_id_static text,
    mode_transport text,
    trip_match text,
    direction_id bigint,
    start_date text,
    start_time text,
    trip_relationship text,
    stop_id text,
    stop_sequence bigint,
    stop_known boolean,
    passage_match text,
    vehicle_id text,
    vehicle_timestamp timestamptz,
    latitude double precision,
    longitude double precision,
    coordinates_valid boolean,
    bearing double precision,
    speed double precision,
    current_status text,
    occupancy_status text,
    PRIMARY KEY (transformation_version, gtfs_version, source, sha256, entity_index)
);

CREATE TABLE IF NOT EXISTS realtime.trip_updates (
    transformation_version text NOT NULL,
    source text NOT NULL,
    provider text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    feed_timestamp timestamptz,
    data_nature text NOT NULL CHECK (data_nature = 'official_realtime'),
    entity_index bigint NOT NULL CHECK (entity_index >= 0),
    entity_id text,
    is_deleted boolean NOT NULL,
    trip_id text,
    route_id text,
    route_id_static text,
    mode_transport text,
    trip_match text,
    direction_id bigint,
    start_date text,
    start_time text,
    trip_relationship text,
    vehicle_id text,
    update_timestamp timestamptz,
    trip_delay bigint,
    stop_update_count bigint,
    PRIMARY KEY (transformation_version, gtfs_version, source, sha256, entity_index)
);

CREATE TABLE IF NOT EXISTS realtime.stop_time_updates (
    transformation_version text NOT NULL,
    source text NOT NULL,
    provider text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    feed_timestamp timestamptz,
    data_nature text NOT NULL CHECK (data_nature = 'official_realtime'),
    entity_index bigint NOT NULL CHECK (entity_index >= 0),
    entity_id text,
    is_deleted boolean NOT NULL,
    trip_id text,
    route_id text,
    route_id_static text,
    mode_transport text,
    trip_match text,
    direction_id bigint,
    start_date text,
    start_time text,
    trip_relationship text,
    vehicle_id text,
    update_timestamp timestamptz,
    trip_delay bigint,
    stop_id text,
    stop_sequence bigint,
    stop_known boolean,
    passage_match text,
    stop_update_index bigint NOT NULL CHECK (stop_update_index >= 0),
    stop_relationship text,
    arrival_time timestamptz,
    departure_time timestamptz,
    arrival_delay bigint,
    departure_delay bigint,
    arrival_uncertainty bigint,
    departure_uncertainty bigint,
    PRIMARY KEY (transformation_version, gtfs_version, source, sha256, entity_index, stop_update_index)
);

CREATE TABLE IF NOT EXISTS realtime.service_alerts (
    transformation_version text NOT NULL,
    source text NOT NULL,
    provider text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    feed_timestamp timestamptz,
    data_nature text NOT NULL CHECK (data_nature = 'official_realtime'),
    entity_index bigint NOT NULL CHECK (entity_index >= 0),
    entity_id text,
    is_deleted boolean NOT NULL,
    title text,
    description text,
    cause text,
    effect text,
    active_period_json text,
    active_period_utc_json text,
    informed_entity_json text,
    alert_json text,
    PRIMARY KEY (transformation_version, gtfs_version, source, sha256, entity_index)
);

CREATE TABLE IF NOT EXISTS realtime.collection_metadata (
    transformation_version text NOT NULL,
    source text NOT NULL,
    provider text NOT NULL,
    sha256 text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    gtfs_version text NOT NULL REFERENCES transport.feeds(gtfs_version),
    feed_timestamp timestamptz,
    data_nature text NOT NULL CHECK (data_nature = 'official_realtime'),
    collection_id text NOT NULL CHECK (collection_id ~ '^[0-9a-f]{64}$'),
    collected_at timestamptz NOT NULL,
    status text NOT NULL,
    http_status bigint,
    raw_bytes bigint,
    compressed_bytes bigint,
    raw_path text,
    entities bigint,
    incrementality bigint,
    deleted_entities bigint,
    feed_age_seconds double precision,
    error text,
    record_json text,
    PRIMARY KEY (transformation_version, gtfs_version, collection_id)
);

CREATE INDEX IF NOT EXISTS rt_vehicle_positions_time_idx ON realtime.vehicle_positions (source, feed_timestamp DESC);

CREATE INDEX IF NOT EXISTS rt_trip_updates_time_idx ON realtime.trip_updates (source, feed_timestamp DESC);

CREATE INDEX IF NOT EXISTS rt_stop_time_updates_time_idx ON realtime.stop_time_updates (stop_id, feed_timestamp DESC);

CREATE INDEX IF NOT EXISTS rt_service_alerts_time_idx ON realtime.service_alerts (source, feed_timestamp DESC);

CREATE INDEX IF NOT EXISTS rt_collection_metadata_time_idx ON realtime.collection_metadata (source, collected_at DESC);
