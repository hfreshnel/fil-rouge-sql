-- RIVEO : référentiel des capacités utilisées pour le PoC, sans affectation historique certifiée.
CREATE TABLE IF NOT EXISTS simulation.vehicle_models (
    modele_id text PRIMARY KEY CHECK (btrim(modele_id) <> ''),
    modele_vehicule text NOT NULL UNIQUE,
    mode_transport text NOT NULL CHECK (mode_transport IN ('BUS', 'METRO')),
    categorie text NOT NULL,
    capacite_vehicule integer NOT NULL CHECK (capacite_vehicule BETWEEN 1 AND 500),
    capacite_assise integer CHECK (capacite_assise >= 0),
    capacite_debout integer CHECK (capacite_debout >= 0),
    admissible_depuis date NOT NULL,
    nature_capacite text NOT NULL CHECK (nature_capacite IN ('exemplaire_documente','maximum_constructeur','constructeur_rouen','hypothese_poc')),
    url_source text,
    CHECK ((capacite_assise IS NULL) = (capacite_debout IS NULL)),
    CHECK (capacite_assise IS NULL OR capacite_assise + capacite_debout = capacite_vehicule),
    CHECK (nature_capacite = 'hypothese_poc' OR (url_source IS NOT NULL AND url_source LIKE 'https://%')),
    UNIQUE (modele_vehicule, mode_transport, capacite_vehicule)
);
COMMENT ON TABLE simulation.vehicle_models IS 'Capacités de référence documentées ou hypothétiques du PoC; ne constitue pas un inventaire historique du parc.';
