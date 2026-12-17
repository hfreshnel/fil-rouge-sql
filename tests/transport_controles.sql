-- Uniquement pour le mini-réseau de tests/conftest.py dans PostgreSQL jetable.
BEGIN;

INSERT INTO transport.venue_stops (gtfs_version, venue_id, stop_id, distance_m)
SELECT gtfs_version, venue_id, stop_id, public.distance_m(lat, lon, stop_lat, stop_lon)
FROM public.venues CROSS JOIN transport.stops WHERE stop_id = '01';

INSERT INTO transport.service_dates VALUES
    ('0007', 'S', '2026-03-30', 2, false, 1, false, 3, 2026, 'scheduled');

-- Une seconde version valide réutilise S. Elle ne doit pas servir de source à un run 0007.
INSERT INTO transport.feeds
    (gtfs_version, feed_version, feed_start_date, feed_end_date, source_archive,
     source_sha256, source_url, data_nature)
SELECT '0008', '0008', feed_start_date, feed_end_date, 'test2.zip',
       repeat('b', 64), source_url, data_nature
FROM transport.feeds WHERE gtfs_version = '0007';
INSERT INTO transport.services VALUES ('0008', 'S');
INSERT INTO transport.service_dates VALUES
    ('0008', 'S', '2026-03-30', 1, true, 1, false, 3, 2026, 'scheduled');

INSERT INTO simulation.runs (gtfs_version, scenario, seed, generator_version, parameters, period)
VALUES ('0007', 'S0', 42, 'test', '{}', daterange('2024-01-01', '2024-01-31', '[]'));

INSERT INTO simulation.service_dates
    (simulation_id, gtfs_version, period, service_date, service_id, source_service_date)
SELECT simulation_id, gtfs_version, period, '2024-01-31', service_id, service_date
FROM simulation.runs JOIN transport.service_dates USING (gtfs_version)
WHERE service_date = '2026-03-28' AND is_active;

INSERT INTO simulation.ridership_hourly
    (simulation_id, gtfs_version, service_date, service_id, route_id, direction_id, stop_id,
     service_hour, ts, boardings, alightings)
VALUES
    (1, '0007', '2024-01-31', 'S', '01', 0, '01', 8,  '2024-01-31 07:00Z', 11, 5),
    (1, '0007', '2024-01-31', 'T', '01', 1, '01', 25, '2024-02-01 00:00Z', 0, 3),
    (1, '0007', '2024-01-31', 'S', '02', 0, '02', 6,  '2024-01-31 05:00Z', 21, 0);

DO $$
BEGIN
    ASSERT (SELECT distance_m = 0 FROM transport.venue_stops);
    ASSERT transport.service_instant('2026-03-29', 0) = '2026-03-28 22:00Z';
    ASSERT transport.service_instant('2026-10-25', 0) = '2026-10-24 23:00Z';
    ASSERT transport.service_instant('2026-12-15', 104280) = '2026-12-16 03:58Z';
    ASSERT (SELECT count(*) FROM analytics.v_ridership_hourly) = 3;
    ASSERT (SELECT bool_and(is_synthetic AND data_nature = 'synthetic') FROM analytics.v_ridership_hourly);
    ASSERT (SELECT scheduled_calls = 2 AND scheduled_trips = 1 AND station_id = 'P' AND boardings = 11
            FROM analytics.v_ridership_hourly WHERE mode = 'bus' AND direction_id = 0);
    ASSERT (SELECT boardings = 21 FROM analytics.v_ridership_hourly WHERE mode = 'metro');
    ASSERT (SELECT alightings = 3 FROM analytics.v_ridership_hourly WHERE ts = '2024-02-01 00:00Z');
END $$;

-- Chaque instruction doit échouer précisément pour le type de contrainte attendu.
CREATE FUNCTION pg_temp.verifier_rejet(instruction text, code_attendu text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE instruction;
    EXCEPTION WHEN integrity_constraint_violation THEN
        IF SQLSTATE <> code_attendu THEN RAISE; END IF;
        RETURN;
    END;
    RAISE EXCEPTION 'Rejet attendu (%), instruction acceptée %', code_attendu, instruction;
END $$;

-- 23503 signifie violation de clé étrangère. 23514 indique un échec de CHECK.
SELECT pg_temp.verifier_rejet($q$UPDATE transport.venue_stops SET stop_id = 'P'$q$, '23503');
SELECT pg_temp.verifier_rejet($q$UPDATE transport.venue_stops SET distance_m = -1$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE transport.stop_times SET arrival_time = '08:59:59'$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE transport.routes SET data_nature = 'synthetic'$q$, '23514');
SELECT pg_temp.verifier_rejet($q$INSERT INTO simulation.service_dates
                                (simulation_id, gtfs_version, period, service_date, service_id, source_service_date)
                                SELECT simulation_id, '0008', period, '2024-01-29', 'S', '2026-03-30'
                                FROM simulation.runs$q$, '23503');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.service_dates SET source_service_date = '2026-03-30'
                                WHERE service_id = 'S'$q$, '23503');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.service_dates SET service_date = '2024-02-01'$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.ridership_hourly SET stop_id = '02'
                                WHERE service_id = 'S' AND route_id = '01'$q$, '23503');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.ridership_hourly SET ts = ts + interval '1 hour'$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.ridership_hourly SET boardings = -1$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.ridership_hourly SET is_synthetic = false$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.ridership_hourly SET data_nature = 'observed'$q$, '23514');
SELECT pg_temp.verifier_rejet($q$UPDATE simulation.runs SET historical_network_reconstructed = false$q$, '23514');

-- L'indice des compteurs n'absorbe aucune des montées ou descentes simulées.
DO $$ BEGIN
    ASSERT (SELECT observe = 60 AND attendu = 30 AND indice = 2 FROM public.v_indice_evenement);
END $$;
ROLLBACK;
