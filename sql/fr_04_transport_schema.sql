-- RIVEO, étape 4. Migration additive sur une base où public.venues existe déjà.
-- Les objets historiques restent dans public. Aucun chargement de données ici.
BEGIN;

CREATE SCHEMA IF NOT EXISTS transport;
CREATE SCHEMA IF NOT EXISTS simulation;
CREATE SCHEMA IF NOT EXISTS analytics;

-- Origine GTFS = midi local du jour de service moins douze heures écoulées.
-- Le décalage n'est pas ramené à 24 h, même au changement d'heure.
CREATE OR REPLACE FUNCTION transport.service_instant(service_day date, seconds_from_origin integer)
RETURNS timestamptz LANGUAGE sql STABLE STRICT AS $$
    SELECT ((service_day + time '12:00') AT TIME ZONE 'Europe/Paris')
           - interval '12 hours' + seconds_from_origin * interval '1 second'
$$;

-- feed_info.parquet enrichi par cleaning_report.json. Une version Astuce désigne
-- une seule archive. Un changement de contenu exige une nouvelle version.
CREATE TABLE IF NOT EXISTS transport.feeds (
    gtfs_version         text PRIMARY KEY CHECK (btrim(gtfs_version) <> ''),
    feed_version         text NOT NULL CHECK (feed_version = gtfs_version),
    feed_publisher_name  text,
    feed_publisher_url   text,
    feed_lang            text,
    feed_start_date      date NOT NULL,
    feed_end_date        date NOT NULL CHECK (feed_end_date >= feed_start_date),
    source_archive       text NOT NULL CHECK (btrim(source_archive) <> ''),
    source_sha256        text NOT NULL UNIQUE CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    source_url           text NOT NULL CHECK (btrim(source_url) <> ''),
    imported_at          timestamptz NOT NULL DEFAULT now(),
    data_nature          text NOT NULL CHECK (data_nature = 'official_reference')
);

CREATE TABLE IF NOT EXISTS transport.agencies (
    gtfs_version    text NOT NULL REFERENCES transport.feeds,
    agency_id       text NOT NULL CHECK (btrim(agency_id) <> ''),
    agency_name     text NOT NULL,
    agency_name_raw text,
    agency_url      text,
    agency_timezone text NOT NULL CHECK (agency_timezone = 'Europe/Paris'),
    agency_lang     text,
    agency_phone    text,
    agency_fare_url text,
    agency_email    text,
    data_nature     text NOT NULL CHECK (data_nature = 'official_reference'),
    PRIMARY KEY (gtfs_version, agency_id)
);

CREATE TABLE IF NOT EXISTS transport.routes (
    gtfs_version         text NOT NULL,
    route_id             text NOT NULL CHECK (btrim(route_id) <> ''),
    agency_id            text NOT NULL,
    route_type           smallint NOT NULL,
    mode                 text NOT NULL,
    route_family         text NOT NULL,
    route_short_name     text,
    route_short_name_raw text,
    route_long_name      text,
    route_long_name_raw  text,
    route_desc           text,
    route_desc_raw       text,
    route_url            text,
    route_color          text,
    route_text_color     text,
    data_nature          text NOT NULL CHECK (data_nature = 'official_reference'),
    PRIMARY KEY (gtfs_version, route_id),
    FOREIGN KEY (gtfs_version, agency_id) REFERENCES transport.agencies,
    CHECK (route_short_name IS NOT NULL OR route_long_name IS NOT NULL),
    CHECK ((route_type = 1 AND mode = 'metro') OR (route_type = 3 AND mode = 'bus'))
);

CREATE TABLE IF NOT EXISTS transport.stops (
    gtfs_version               text NOT NULL REFERENCES transport.feeds,
    stop_id                    text NOT NULL CHECK (btrim(stop_id) <> ''),
    stop_code                  text,
    stop_name                  text NOT NULL,
    stop_name_raw              text,
    stop_desc                  text,
    stop_desc_raw              text,
    stop_lat                   double precision NOT NULL CHECK (stop_lat BETWEEN -90 AND 90),
    stop_lon                   double precision NOT NULL CHECK (stop_lon BETWEEN -180 AND 180),
    zone_id                    text,
    stop_url                   text,
    stop_timezone              text,
    location_type              smallint NOT NULL CHECK (location_type IN (0, 1)),
    wheelchair_boarding        smallint CHECK (wheelchair_boarding BETWEEN 0 AND 2),
    parent_station             text,
    station_id                 text NOT NULL CHECK (station_id = coalesce(parent_station, stop_id)),
    station_route_count        integer NOT NULL CHECK (station_route_count >= 0),
    station_outgoing_transfers integer NOT NULL CHECK (station_outgoing_transfers >= 0),
    data_nature                text NOT NULL CHECK (data_nature = 'official_reference'),
    -- Ces deux clés typées empêchent de desservir une station parente comme un quai
    -- ou de désigner un quai comme station parente. Elles sont calculées par PostgreSQL.
    platform_id text GENERATED ALWAYS AS (CASE WHEN location_type = 0 THEN stop_id END) STORED,
    parent_id   text GENERATED ALWAYS AS (CASE WHEN location_type = 1 THEN stop_id END) STORED,
    PRIMARY KEY (gtfs_version, stop_id),
    UNIQUE (gtfs_version, platform_id),
    UNIQUE (gtfs_version, platform_id, station_id),
    UNIQUE (gtfs_version, parent_id),
    CHECK (location_type = 0 OR parent_station IS NULL),
    FOREIGN KEY (gtfs_version, parent_station) REFERENCES transport.stops (gtfs_version, parent_id)
        DEFERRABLE INITIALLY DEFERRED
);

-- Les services et tracés se répètent sur plusieurs dates ou points. Ces deux
-- répertoires fournissent une clé unique pour les courses, sans inventer de date.
CREATE TABLE IF NOT EXISTS transport.services (
    gtfs_version text NOT NULL REFERENCES transport.feeds,
    service_id   text NOT NULL CHECK (btrim(service_id) <> ''),
    PRIMARY KEY (gtfs_version, service_id)
);

CREATE TABLE IF NOT EXISTS transport.service_dates (
    gtfs_version   text NOT NULL,
    service_id     text NOT NULL,
    service_date   date NOT NULL,
    exception_type smallint CHECK (exception_type IN (1, 2)),
    is_active      boolean NOT NULL CHECK (is_active = (exception_type IS DISTINCT FROM 2)),
    day_of_week    smallint NOT NULL CHECK (day_of_week = extract(isodow FROM service_date)),
    is_weekend     boolean NOT NULL CHECK (is_weekend = (day_of_week >= 6)),
    month          smallint NOT NULL CHECK (month = extract(month FROM service_date)),
    year           smallint NOT NULL CHECK (year = extract(year FROM service_date)),
    data_nature    text NOT NULL CHECK (data_nature = 'scheduled'),
    PRIMARY KEY (gtfs_version, service_id, service_date),
    FOREIGN KEY (gtfs_version, service_id) REFERENCES transport.services,
    UNIQUE (gtfs_version, service_id, service_date, is_active)
);

CREATE TABLE IF NOT EXISTS transport.shape_ids (
    gtfs_version text NOT NULL REFERENCES transport.feeds,
    shape_id     text NOT NULL CHECK (btrim(shape_id) <> ''),
    PRIMARY KEY (gtfs_version, shape_id)
);

CREATE TABLE IF NOT EXISTS transport.shapes (
    gtfs_version        text NOT NULL,
    shape_id            text NOT NULL,
    shape_pt_sequence   integer NOT NULL CHECK (shape_pt_sequence >= 0),
    shape_pt_lat        double precision NOT NULL CHECK (shape_pt_lat BETWEEN -90 AND 90),
    shape_pt_lon        double precision NOT NULL CHECK (shape_pt_lon BETWEEN -180 AND 180),
    shape_dist_traveled double precision CHECK (shape_dist_traveled >= 0 AND shape_dist_traveled < 'Infinity'),
    data_nature         text NOT NULL CHECK (data_nature = 'official_reference'),
    PRIMARY KEY (gtfs_version, shape_id, shape_pt_sequence),
    FOREIGN KEY (gtfs_version, shape_id) REFERENCES transport.shape_ids
);

CREATE TABLE IF NOT EXISTS transport.transfers (
    gtfs_version      text NOT NULL,
    from_stop_id      text NOT NULL,
    to_stop_id        text NOT NULL,
    transfer_type     smallint NOT NULL CHECK (transfer_type BETWEEN 0 AND 3),
    min_transfer_time integer CHECK (min_transfer_time >= 0),
    data_nature       text NOT NULL CHECK (data_nature = 'official_reference'),
    PRIMARY KEY (gtfs_version, from_stop_id, to_stop_id),
    FOREIGN KEY (gtfs_version, from_stop_id) REFERENCES transport.stops,
    FOREIGN KEY (gtfs_version, to_stop_id) REFERENCES transport.stops,
    CHECK (transfer_type <> 2 OR min_transfer_time IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS transport.trips (
    gtfs_version            text NOT NULL,
    trip_id                 text NOT NULL CHECK (btrim(trip_id) <> ''),
    route_id                text NOT NULL,
    service_id              text NOT NULL,
    direction_id            smallint NOT NULL CHECK (direction_id IN (0, 1)),
    shape_id                text,
    trip_headsign           text,
    trip_headsign_raw       text,
    trip_short_name         text,
    trip_short_name_raw     text,
    block_id                text,
    wheelchair_accessible   smallint CHECK (wheelchair_accessible BETWEEN 0 AND 2),
    bikes_allowed           smallint CHECK (bikes_allowed BETWEEN 0 AND 2),
    stop_count              integer NOT NULL CHECK (stop_count >= 2),
    distinct_stops          integer NOT NULL CHECK (distinct_stops BETWEEN 1 AND stop_count),
    first_departure_seconds integer NOT NULL CHECK (first_departure_seconds >= 0),
    last_arrival_seconds    integer NOT NULL,
    duration_seconds        integer NOT NULL CHECK (duration_seconds >= 0),
    data_nature             text NOT NULL CHECK (data_nature = 'scheduled'),
    PRIMARY KEY (gtfs_version, trip_id),
    FOREIGN KEY (gtfs_version, route_id) REFERENCES transport.routes,
    FOREIGN KEY (gtfs_version, service_id) REFERENCES transport.services,
    FOREIGN KEY (gtfs_version, shape_id) REFERENCES transport.shape_ids,
    CHECK (duration_seconds = last_arrival_seconds - first_departure_seconds)
);

CREATE TABLE IF NOT EXISTS transport.stop_times (
    gtfs_version         text NOT NULL,
    trip_id              text NOT NULL,
    stop_sequence        integer NOT NULL CHECK (stop_sequence >= 0),
    stop_id              text NOT NULL,
    arrival_time         text NOT NULL,
    departure_time       text NOT NULL,
    arrival_seconds      integer NOT NULL CHECK (arrival_seconds >= 0),
    departure_seconds    integer NOT NULL CHECK (departure_seconds >= arrival_seconds),
    arrival_day_offset   smallint NOT NULL CHECK (arrival_day_offset = arrival_seconds / 86400),
    departure_day_offset smallint NOT NULL CHECK (departure_day_offset = departure_seconds / 86400),
    arrival_clock        time NOT NULL CHECK (extract(epoch FROM arrival_clock) = arrival_seconds % 86400),
    departure_clock      time NOT NULL CHECK (extract(epoch FROM departure_clock) = departure_seconds % 86400),
    pickup_type          smallint NOT NULL CHECK (pickup_type BETWEEN 0 AND 3),
    drop_off_type        smallint NOT NULL CHECK (drop_off_type BETWEEN 0 AND 3),
    stop_headsign        text,
    stop_headsign_raw    text,
    shape_dist_traveled  double precision CHECK (shape_dist_traveled >= 0 AND shape_dist_traveled < 'Infinity'),
    timepoint            smallint CHECK (timepoint IN (0, 1)),
    data_nature          text NOT NULL CHECK (data_nature = 'scheduled'),
    PRIMARY KEY (gtfs_version, trip_id, stop_sequence),
    FOREIGN KEY (gtfs_version, trip_id) REFERENCES transport.trips,
    FOREIGN KEY (gtfs_version, stop_id) REFERENCES transport.stops (gtfs_version, platform_id),
    CHECK (arrival_time ~ '^[0-9]{1,2}:[0-5][0-9]:[0-5][0-9]$'
           AND extract(epoch FROM arrival_time::interval) = arrival_seconds),
    CHECK (departure_time ~ '^[0-9]{1,2}:[0-5][0-9]:[0-5][0-9]$'
           AND extract(epoch FROM departure_time::interval) = departure_seconds)
);

CREATE TABLE IF NOT EXISTS transport.service_profiles (
    gtfs_version            text NOT NULL,
    service_id              text NOT NULL,
    route_id                text NOT NULL,
    direction_id            smallint NOT NULL CHECK (direction_id IN (0, 1)),
    stop_id                 text NOT NULL,
    station_id              text NOT NULL,
    service_hour            smallint NOT NULL CHECK (service_hour BETWEEN 0 AND 99),
    day_offset              smallint NOT NULL CHECK (day_offset = service_hour / 24),
    clock_hour              smallint NOT NULL CHECK (clock_hour = service_hour % 24),
    scheduled_calls         integer NOT NULL CHECK (scheduled_calls > 0),
    scheduled_trips         integer NOT NULL CHECK (scheduled_trips BETWEEN 1 AND scheduled_calls),
    regular_pickups         integer NOT NULL CHECK (regular_pickups BETWEEN 0 AND scheduled_calls),
    regular_drop_offs       integer NOT NULL CHECK (regular_drop_offs BETWEEN 0 AND scheduled_calls),
    first_departure_seconds integer NOT NULL CHECK (first_departure_seconds >= 0),
    last_departure_seconds  integer NOT NULL CHECK (last_departure_seconds >= first_departure_seconds),
    data_nature             text NOT NULL CHECK (data_nature = 'scheduled'),
    PRIMARY KEY (gtfs_version, service_id, route_id, direction_id, stop_id, service_hour),
    FOREIGN KEY (gtfs_version, service_id) REFERENCES transport.services,
    FOREIGN KEY (gtfs_version, route_id) REFERENCES transport.routes,
    FOREIGN KEY (gtfs_version, stop_id, station_id)
        REFERENCES transport.stops (gtfs_version, platform_id, station_id),
    CHECK (first_departure_seconds / 3600 = service_hour AND last_departure_seconds / 3600 = service_hour)
);

CREATE TABLE IF NOT EXISTS transport.line_calendar (
    gtfs_version            text NOT NULL,
    route_id                text NOT NULL,
    service_date            date NOT NULL,
    scheduled_trips         integer NOT NULL CHECK (scheduled_trips > 0),
    first_departure_seconds integer NOT NULL CHECK (first_departure_seconds >= 0),
    last_arrival_seconds    integer NOT NULL,
    amplitude_seconds       integer NOT NULL CHECK (amplitude_seconds >= 0),
    first_departure_utc     timestamptz NOT NULL,
    last_arrival_utc        timestamptz NOT NULL,
    data_nature             text NOT NULL CHECK (data_nature = 'scheduled'),
    PRIMARY KEY (gtfs_version, route_id, service_date),
    FOREIGN KEY (gtfs_version, route_id) REFERENCES transport.routes,
    CHECK (amplitude_seconds = last_arrival_seconds - first_departure_seconds),
    CHECK (first_departure_utc = transport.service_instant(service_date, first_departure_seconds)),
    CHECK (last_arrival_utc = transport.service_instant(service_date, last_arrival_seconds))
);

-- Liaison indépendante du recalcul de public.event_zone. Le rayon est choisi à l'analyse.
CREATE TABLE IF NOT EXISTS transport.venue_stops (
    gtfs_version text NOT NULL,
    venue_id     bigint NOT NULL REFERENCES public.venues (venue_id),
    stop_id      text NOT NULL,
    distance_m   double precision NOT NULL CHECK (distance_m >= 0 AND distance_m < 'Infinity'),
    PRIMARY KEY (gtfs_version, venue_id, stop_id),
    FOREIGN KEY (gtfs_version, stop_id) REFERENCES transport.stops (gtfs_version, platform_id)
);

CREATE INDEX IF NOT EXISTS trips_route_service_idx ON transport.trips (gtfs_version, route_id, service_id);
CREATE INDEX IF NOT EXISTS stops_station_idx ON transport.stops (gtfs_version, station_id);
CREATE INDEX IF NOT EXISTS stop_times_stop_idx ON transport.stop_times (gtfs_version, stop_id, departure_seconds);
CREATE INDEX IF NOT EXISTS service_dates_active_idx ON transport.service_dates (gtfs_version, service_date, service_id)
    WHERE is_active;
CREATE INDEX IF NOT EXISTS profiles_stop_idx ON transport.service_profiles (gtfs_version, stop_id, service_hour);
CREATE INDEX IF NOT EXISTS venue_stops_distance_idx ON transport.venue_stops (gtfs_version, venue_id, distance_m);

-- Chaque simulation utilise exactement une version du réseau. La période porte
-- sur les jours de service, y compris les départs après minuit du dernier jour.
CREATE TABLE IF NOT EXISTS simulation.runs (
    simulation_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    gtfs_version      text NOT NULL REFERENCES transport.feeds,
    scenario          text NOT NULL CHECK (btrim(scenario) <> ''),
    seed              bigint NOT NULL,
    generator_version text NOT NULL CHECK (btrim(generator_version) <> ''),
    parameters        jsonb NOT NULL CHECK (jsonb_typeof(parameters) = 'object'),
    period            daterange NOT NULL CHECK (
        NOT isempty(period) AND NOT lower_inf(period) AND NOT upper_inf(period)
        AND isfinite(lower(period)) AND isfinite(upper(period))
    ),
    generated_at      timestamptz NOT NULL DEFAULT now(),
    historical_network_reconstructed boolean NOT NULL DEFAULT true CHECK (historical_network_reconstructed),
    data_nature       text NOT NULL DEFAULT 'synthetic' CHECK (data_nature = 'synthetic'),
    UNIQUE (simulation_id, gtfs_version, period)
);

-- La date projetée peut précéder la validité du flux. Sa date modèle doit
-- correspondre à un service actif du flux publié, même en cas d'exception.
CREATE TABLE IF NOT EXISTS simulation.service_dates (
    simulation_id       bigint NOT NULL,
    gtfs_version        text NOT NULL,
    period              daterange NOT NULL,
    service_date        date NOT NULL CHECK (service_date <@ period),
    service_id          text NOT NULL,
    source_service_date date NOT NULL,
    source_active       boolean GENERATED ALWAYS AS (true) STORED,
    data_nature         text NOT NULL DEFAULT 'simulated_schedule' CHECK (data_nature = 'simulated_schedule'),
    PRIMARY KEY (simulation_id, gtfs_version, service_date, service_id),
    FOREIGN KEY (simulation_id, gtfs_version, period) REFERENCES simulation.runs
        (simulation_id, gtfs_version, period),
    FOREIGN KEY (gtfs_version, service_id, source_service_date, source_active)
        REFERENCES transport.service_dates (gtfs_version, service_id, service_date, is_active)
);

-- Le profil horaire source fournit le nombre de courses et de passages.
-- Conserver le service permet de retracer la projection en cas de chevauchement.
CREATE TABLE IF NOT EXISTS simulation.ridership_hourly (
    simulation_id bigint NOT NULL,
    gtfs_version  text NOT NULL,
    service_date  date NOT NULL,
    service_id    text NOT NULL,
    route_id      text NOT NULL,
    direction_id  smallint NOT NULL,
    stop_id       text NOT NULL,
    service_hour  smallint NOT NULL,
    ts            timestamptz NOT NULL CHECK (ts = transport.service_instant(service_date, service_hour * 3600)),
    boardings     integer NOT NULL CHECK (boardings >= 0),
    alightings    integer NOT NULL CHECK (alightings >= 0),
    is_synthetic  boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    data_nature   text NOT NULL DEFAULT 'synthetic' CHECK (data_nature = 'synthetic'),
    PRIMARY KEY (simulation_id, gtfs_version, service_date, service_id, route_id, direction_id, stop_id, service_hour),
    FOREIGN KEY (simulation_id, gtfs_version, service_date, service_id) REFERENCES simulation.service_dates,
    FOREIGN KEY (gtfs_version, service_id, route_id, direction_id, stop_id, service_hour)
        REFERENCES transport.service_profiles
);

CREATE INDEX IF NOT EXISTS ridership_stop_ts_idx ON simulation.ridership_hourly (simulation_id, stop_id, ts);

-- Un créneau par simulation, ligne, sens et quai. Les services qui se recouvrent
-- sont additionnés. Une absence de données reste une absence de ligne.
CREATE OR REPLACE VIEW analytics.v_ridership_hourly AS
SELECT h.simulation_id, h.gtfs_version, r.mode, h.route_id, h.direction_id,
       p.station_id, h.stop_id, h.ts,
       sum(p.scheduled_calls) AS scheduled_calls,
       sum(p.scheduled_trips) AS scheduled_trips,
       sum(h.boardings) AS boardings, sum(h.alightings) AS alightings,
       h.is_synthetic, h.data_nature
FROM simulation.ridership_hourly AS h
JOIN transport.service_profiles AS p
    USING (gtfs_version, service_id, route_id, direction_id, stop_id, service_hour)
JOIN transport.routes AS r USING (gtfs_version, route_id)
GROUP BY h.simulation_id, h.gtfs_version, r.mode, h.route_id, h.direction_id,
         p.station_id, h.stop_id, h.ts, h.is_synthetic, h.data_nature;

COMMENT ON SCHEMA transport IS 'RIVEO · Référentiel Astuce et offre théorique publiée, sans mesure de voyageurs.';
COMMENT ON SCHEMA simulation IS 'RIVEO · Projection historique du GTFS et fréquentation synthétique du PoC.';
COMMENT ON VIEW analytics.v_ridership_hourly IS
    'Fréquentation synthétique par quai, ligne, sens, instant et simulation. Seuls les créneaux simulés figurent ici.';

COMMIT;
