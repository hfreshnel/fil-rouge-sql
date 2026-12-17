"""Tests de la génération de la Dataset Card et de la publication (etl/publish_hub.py).

Aucun accès à la base ni à Hugging Face : les fichiers Parquet sont créés dans un dossier
temporaire et l'API Hugging Face est remplacée par une fausse classe.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import etl.publish_hub as publish_hub


def ecrire_parquet(dossier, nom, lignes):
    pq.write_table(pa.Table.from_pylist(lignes), dossier / f"{nom}.parquet")


@pytest.fixture
def export_minimal(tmp_path):
    """Crée un petit export : 1 événement, 2 occurrences, 2 lignes d'indice, 3 événements en couverture."""
    utc = timezone.utc
    ecrire_parquet(tmp_path, "events", [{"event_uid": 1, "title": "Concert"}])
    ecrire_parquet(tmp_path, "occurrences", [
        {"event_uid": 1, "begin_ts": datetime(2026, 6, 12, 20, tzinfo=utc)},
        {"event_uid": 1, "begin_ts": datetime(2026, 6, 10, 20, tzinfo=utc)},
    ])
    ecrire_parquet(tmp_path, "indices", [
        {"event_uid": 1, "indice": 1.5},
        {"event_uid": 1, "indice": None},   # indice non calculable
    ])
    ecrire_parquet(tmp_path, "coverage", [
        {"event_uid": 1, "coverage_category": "5. au moins un indice"},
        {"event_uid": 2, "coverage_category": "2. aucun capteur à proximité"},
        {"event_uid": 3, "coverage_category": "5. au moins un indice"},
    ])
    return tmp_path


def test_statistiques_calculees_depuis_les_parquets(export_minimal):
    stats = publish_hub.statistiques_export(export_minimal)

    assert stats["lignes"] == {"events": 1, "occurrences": 2, "indices": 2, "coverage": 3}
    # L'indice NULL n'est pas compté comme calculé
    assert stats["indices_calcules"] == 1
    # Catégories triées par libellé
    assert stats["couverture"] == {
        "2. aucun capteur à proximité": 1,
        "5. au moins un indice": 2,
    }
    assert stats["premiere_occurrence"] == "10/06/2026"
    assert stats["derniere_occurrence"] == "12/06/2026"


def test_card_declare_jeu_limites_et_version(export_minimal):
    stats = publish_hub.statistiques_export(export_minimal)

    chemin = publish_hub.ecrire_card(
        export_minimal, stats, "v1.1", "synthetique", "groupe/depot"
    )
    card = chemin.read_text(encoding="utf-8")

    # Métadonnées YAML lues par Hugging Face, avec une configuration par fichier
    assert card.startswith("---\n")
    assert "config_name: indices" in card
    # Jeu utilisé, limite imposée par l'énoncé et version
    assert "données FICTIVES" in card
    assert "Ce n'est pas un taux d'usage" in card
    assert "Version : `v1.1`" in card
    # Chiffres calculés et mis en forme à la française
    assert "| 5. au moins un indice | 2 | 66,7 % |" in card
    assert 'load_dataset("groupe/depot", "indices")' in card


def test_publication_refusee_si_le_tag_existe(tmp_path, monkeypatch):
    envois = []

    class FausseApi:
        def __init__(self, token):
            pass

        def create_repo(self, **kwargs):
            pass

        def list_repo_refs(self, repo_id, repo_type):
            return SimpleNamespace(tags=[SimpleNamespace(name="v1.0")])

        def upload_folder(self, **kwargs):
            envois.append(kwargs)

    monkeypatch.setenv("HF_TOKEN", "jeton-de-test")
    monkeypatch.setattr(publish_hub, "HfApi", FausseApi)

    with pytest.raises(RuntimeError, match="existe déjà"):
        publish_hub.publish_dataset(tmp_path, "groupe/depot", "v1.0")

    # Rien n'a été envoyé : le contrôle a lieu avant la publication
    assert envois == []
