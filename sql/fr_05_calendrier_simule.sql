-- RIVEO, étape 6. Le script d'import généré englobe ce DDL et l'appel dans une transaction.
CREATE TABLE IF NOT EXISTS simulation.calendar_days (
    simulation_id bigint NOT NULL,
    gtfs_version text NOT NULL,
    period daterange NOT NULL,
    service_date date NOT NULL CHECK (service_date <@ period),
    source_service_date date,
    method text NOT NULL CHECK (method IN (
        'same_date', 'same_weekday', 'other_workday', 'holiday', 'holiday_sunday', 'may_day_no_service'
    )),
    is_holiday boolean NOT NULL,
    is_school_break boolean NOT NULL,
    data_nature text NOT NULL DEFAULT 'simulated_schedule' CHECK (data_nature = 'simulated_schedule'),
    is_synthetic boolean GENERATED ALWAYS AS (true) STORED,
    PRIMARY KEY (simulation_id, service_date),
    FOREIGN KEY (simulation_id, gtfs_version, period)
        REFERENCES simulation.runs (simulation_id, gtfs_version, period),
    CHECK ((source_service_date IS NULL) = (method = 'may_day_no_service')),
    CHECK (method <> 'same_date' OR service_date = source_service_date),
    CHECK (method <> 'same_weekday' OR extract(isodow FROM service_date) = extract(isodow FROM source_service_date)),
    CHECK (method <> 'may_day_no_service' OR
           (is_holiday AND extract(month FROM service_date) = 5 AND extract(day FROM service_date) = 1))
);

-- Utiliser ce lien avant de rejoindre les profils horaires. Un service peut
-- inclure T5 et d'autres lignes déjà ouvertes à la date projetée.
CREATE OR REPLACE VIEW simulation.v_service_routes AS
WITH offre AS (
    SELECT gtfs_version, service_id, route_id, count(*) AS projected_trips,
           min(first_departure_seconds) AS first_departure_seconds,
           max(last_arrival_seconds) AS last_arrival_seconds
    FROM transport.trips GROUP BY gtfs_version, service_id, route_id
)
SELECT d.simulation_id, d.gtfs_version, d.service_date, d.source_service_date,
       d.service_id, o.route_id, o.projected_trips, o.first_departure_seconds, o.last_arrival_seconds,
       d.data_nature, true AS is_synthetic
FROM simulation.service_dates d
JOIN simulation.calendar_days j USING (simulation_id, gtfs_version, service_date, source_service_date)
JOIN simulation.runs r USING (simulation_id, gtfs_version)
JOIN offre o USING (gtfs_version, service_id)
WHERE d.service_date >= coalesce((r.parameters->'route_start_dates'->>o.route_id)::date, '-infinity'::date);

CREATE OR REPLACE VIEW simulation.v_line_calendar AS
WITH quotidien AS (
    SELECT simulation_id, gtfs_version, service_date, source_service_date, route_id,
           sum(projected_trips)::bigint AS projected_trips,
           min(first_departure_seconds) AS first_departure_seconds,
           max(last_arrival_seconds) AS last_arrival_seconds
    FROM simulation.v_service_routes
    GROUP BY simulation_id, gtfs_version, service_date, source_service_date, route_id
)
SELECT q.*, r.mode, r.agency_id,
       last_arrival_seconds - first_departure_seconds AS amplitude_seconds,
       transport.service_instant(service_date, first_departure_seconds) AS first_departure_utc,
       transport.service_instant(service_date, last_arrival_seconds) AS last_arrival_utc,
       'simulated_schedule'::text AS data_nature, true AS is_synthetic
FROM quotidien q JOIN transport.routes r USING (gtfs_version, route_id);

CREATE OR REPLACE FUNCTION simulation.register_calendar(plan jsonb)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    bilan jsonb := plan->'report';
    version_source text := bilan->>'version_gtfs';
    periode daterange := daterange((bilan->>'debut')::date, (bilan->>'fin')::date, '[]');
    numero bigint;
    total_lignes bigint;
    total_modes jsonb;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('riveo.simulation.calendar'));
    IF NOT EXISTS (SELECT FROM transport.feeds
                   WHERE gtfs_version = version_source AND source_sha256 = bilan->>'source_sha256')
       OR bilan->>'data_nature' IS DISTINCT FROM 'simulated_schedule'
       OR bilan->>'frequentation_generee' IS DISTINCT FROM 'false' THEN
        RAISE EXCEPTION 'Calendrier incompatible avec le GTFS chargé';
    END IF;
    SELECT simulation_id INTO numero FROM simulation.runs
    WHERE gtfs_version = version_source AND scenario = 'S0' AND period = periode
      AND generator_version = bilan->>'generator_version' AND parameters = bilan;
    IF numero IS NULL THEN
        INSERT INTO simulation.runs (gtfs_version, scenario, seed, generator_version, parameters, period)
        VALUES (version_source, 'S0', 0, bilan->>'generator_version', bilan, periode)
        RETURNING simulation_id INTO numero;

        INSERT INTO simulation.calendar_days
            (simulation_id, gtfs_version, period, service_date, source_service_date, method, is_holiday, is_school_break)
        SELECT numero, version_source, periode, j.*
        FROM jsonb_to_recordset(plan->'days') AS j(
            service_date date, source_service_date date, method text, is_holiday boolean, is_school_break boolean
        );
        INSERT INTO simulation.service_dates
            (simulation_id, gtfs_version, period, service_date, service_id, source_service_date)
        SELECT numero, version_source, periode, j.service_date, s.service_id, j.source_service_date
        FROM simulation.calendar_days j JOIN transport.service_dates s
          ON j.gtfs_version = s.gtfs_version AND j.source_service_date = s.service_date AND s.is_active
        WHERE j.simulation_id = numero;
    END IF;

    IF (SELECT count(*) FROM simulation.calendar_days WHERE simulation_id = numero)
            <> upper(periode) - lower(periode)
       OR (SELECT count(*) FROM simulation.service_dates WHERE simulation_id = numero)
            IS DISTINCT FROM (bilan->'volumes'->>'service_dates')::bigint
       OR EXISTS (
           SELECT service_date, source_service_date, method, is_holiday, is_school_break
           FROM simulation.calendar_days WHERE simulation_id = numero
           EXCEPT
           SELECT * FROM jsonb_to_recordset(plan->'days') AS j(
               service_date date, source_service_date date, method text, is_holiday boolean, is_school_break boolean
           )
       ) THEN
        RAISE EXCEPTION 'Calendrier journalier incomplet ou modifié';
    END IF;
    SELECT sum(n), coalesce(jsonb_object_agg(mode, courses), '{}'::jsonb)
    INTO total_lignes, total_modes
    FROM (
        SELECT mode, count(*) AS n, sum(projected_trips) AS courses
        FROM simulation.v_line_calendar WHERE simulation_id = numero GROUP BY mode
    ) m;
    IF coalesce(total_lignes, 0) IS DISTINCT FROM (bilan->'volumes'->>'line_calendar')::bigint
       OR total_modes IS DISTINCT FROM bilan->'courses_projetees' THEN
        RAISE EXCEPTION 'Offre projetée différente entre Python et PostgreSQL';
    END IF;
    RETURN numero;
END $$;
