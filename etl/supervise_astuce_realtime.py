"""Test d'endurance borne du pipeline ASTUCE, avec rapport et sans purge."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid

INTERVALS = {
    "positions_transdev": 60, "positions_tni": 60,
    "horaires_transdev": 300, "horaires_tae": 300,
    "horaires_tni": 300, "alertes_astuce": 300,
}
MIN_FREE = 15 * 1024**3


def utc_now():
    return datetime.now(timezone.utc)


def expected_sources(cycles):
    return {s: cycles if interval == 60 else (cycles + 4)//5
            for s, interval in INTERVALS.items()}


def cooldown_seconds(root, now):
    """Prudence entre deux executions, selon les dates reelles de collecte."""
    remaining = 0.0
    for path in sorted((root / "journal").glob("????-??-??.jsonl")):
        day = datetime.strptime(path.stem, "%Y-%m-%d").date()
        if day > now.date():
            raise ValueError("Journal date dans le futur : verifier l'horloge")
        if day < (now - timedelta(days=1)).date():
            continue
        with path.open(encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                source = rec["source"]
                if source not in INTERVALS:
                    continue
                stamp = datetime.fromisoformat(rec["collected_at"])
                if stamp.tzinfo is None or stamp > now:
                    raise ValueError("Horodatage de collecte invalide : verifier l'horloge")
                remaining = max(remaining, INTERVALS[source] - (now-stamp).total_seconds())
    return math.ceil(remaining)


def summarize(events, cycles):
    collections = [e for e in events if e.get("event") == "collecte"]
    completed = [e for e in events if e.get("event") == "cycle"]
    errors = [e for e in events if e.get("event") in ("erreur", "interruption")]
    statuses = Counter(e.get("statut", "absent") for e in collections)
    sources = Counter(e.get("source", "absent") for e in collections)
    by_source = {s: dict(Counter(e.get("statut", "absent") for e in collections
                                if e.get("source") == s)) for s in INTERVALS}
    freshness = {}
    for source in INTERVALS:
        ages = [e.get("age") for e in collections if e.get("source") == source
                and e.get("statut") in ("ok", "empty")]
        valid = [a for a in ages if isinstance(a, (int, float)) and math.isfinite(a)]
        freshness[source] = dict(ages_mesures=len(valid), ages_absents=len(ages)-len(valid),
                                 age_min_s=min(valid, default=None), age_max_s=max(valid, default=None))
    expected = expected_sources(cycles)
    confirmed = sum(e["collectes"] for e in completed)
    requests = sum(e["requetes"] for e in completed)
    issues = []
    if [e.get("numero") for e in completed] != list(range(1, cycles+1)):
        issues.append("cycles_incomplets")
    if dict(sources) != expected or requests != sum(expected.values()):
        issues.append("requetes_non_conformes")
    if confirmed != len(collections):
        issues.append("collectes_non_confirmees")
    if errors or any(s not in ("ok", "empty") for s in statuses):
        issues.append("erreurs_collecte_ou_pipeline")
    if any(e.get("erreurs_cumulees") != 0 for e in completed):
        issues.append("erreurs_cumulees")
    return dict(cycles_attendus=cycles, cycles_termines=len(completed),
                requetes_attendues=sum(expected.values()), requetes_effectuees=len(collections),
                collectes_confirmees=confirmed, statuts=dict(statuses),
                statuts_par_source=by_source, fraicheur_flux=freshness, nouvelles_lignes=sum(e["nouvelles_lignes"] for e in completed),
                anomalies=issues)


def check_audit(data):
    return (data.get("statut") == "audit_termine" and data.get("mode") == "lecture_seule"
            and data.get("anomalies_bloquantes") is False
            and data.get("purge_autorisee") is False
            and data["journaux"]["collectes_en_attente"] == 0)


def audit_delta(before, after):
    return dict(
        collectes=after["journaux"]["collectes_confirmees"]-before["journaux"]["collectes_confirmees"],
        octets_raw=after["raw"]["octets"]-before["raw"]["octets"],
        octets_cleaned=after["cleaned"]["octets"]-before["cleaned"]["octets"],
        octets_postgresql=after["octets_total_tables_realtime"]-before["octets_total_tables_realtime"],
        lignes_postgresql={t: after["postgresql"][t]["lignes"]-v["lignes"]
                           for t, v in before["postgresql"].items()})


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), ensure_ascii=False), flush=True)


def safe_event(event):
    """Conserver les compteurs sans exposer des messages d'exception contenant un DSN."""
    if event.get("event") == "erreur":
        return {"event": "erreur", "type": event.get("type", "inconnu")}
    return event


def safe_result(data):
    if data.get("statut") in ("audit_interrompu", "aggregation_interrompue"):
        return {k: v for k, v in data.items() if k != "message"}
    return data


def stop_child(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def run_module(module, args, folder, phase, timeout, stream=False):
    """Sous-processus dans le meme environnement Python ; delai total borne."""
    command = [sys.executable, "-u", "-m", module, *args]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1", PGCONNECT_TIMEOUT="15")
    emit("phase", nom=phase)
    started = time.monotonic()
    lines = []
    events = []
    error = None
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, encoding="utf-8", errors="replace", bufsize=1)
    pending = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                pending.put(line)
        finally:
            pending.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        while True:
            left = timeout - (time.monotonic()-started)
            if left <= 0:
                raise TimeoutError(phase)
            try:
                line = pending.get(timeout=min(2, left))
            except queue.Empty:
                continue
            if line is None:
                break
            if stream:
                try:
                    event = safe_event(json.loads(line))
                except (ValueError, AttributeError, TypeError):
                    error = "sortie_non_structuree"
                    continue
                events.append(event)
                print(json.dumps(event, ensure_ascii=False), flush=True)
            else:
                lines.append(line)
        rc = proc.wait(timeout=max(1, timeout-(time.monotonic()-started)))
    except KeyboardInterrupt:
        stop_child(proc)
        rc, error = 130, "interruption_utilisateur"
    except (TimeoutError, subprocess.TimeoutExpired):
        stop_child(proc)
        rc, error = 124, "delai_total_depasse"
    finally:
        if proc.poll() is None:
            stop_child(proc)
        thread.join(timeout=2)
        proc.stdout.close()

    data = {}
    if not stream:
        try:
            parsed = json.loads("".join(lines))
            if not isinstance(parsed, dict):
                raise ValueError("Objet JSON attendu")
            data = safe_result(parsed)
        except (ValueError, TypeError):
            error = error or "sortie_non_structuree"
    result = dict(code_retour=rc, duree_s=round(time.monotonic()-started, 2),
                  erreur=error, resultat=data, evenements=events)
    (folder / (phase+".json")).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    emit("phase_terminee", nom=phase, code_retour=rc, erreur=error)
    return result


def success(phase):
    return phase["code_retour"] == 0 and phase["erreur"] is None


def supervise(root, version, cycles, folder, runner=run_module, sleep=time.sleep):
    common = ["--root", str(root), "--gtfs-version", version]
    report = dict(statut="en_cours", version_supervision="supervision-1", gtfs_version=version,
                  debut_utc=utc_now().isoformat(), cycles_demandes=cycles,
                  purge=False, phases={}, anomalies=[])
    began = time.monotonic()

    def save():
        report["duree_s"] = round(time.monotonic()-began, 2)
        path = folder / "rapport.json"
        tmp = folder / "rapport.tmp"
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def phase(name, module, extra, timeout, stream=False):
        result = runner(module, common+extra, folder, name, timeout, stream)
        # Les details de chaque phase restent dans son fichier JSON.
        report["phases"][name] = {k:v for k,v in result.items() if k != "evenements"}
        save()
        if result["code_retour"] == 130:
            raise KeyboardInterrupt
        return result

    def check(condition, message):
        if not condition:
            report["anomalies"].append(message)
        return condition

    try:
        save()
        if not check(shutil.disk_usage(root).free >= MIN_FREE, "disque_libre_inferieur_15_gio"):
            return report
        replay = phase("01_reprise", "etl.run_astuce_realtime", ["--replay-only"], 600, True)
        if not check(success(replay) and any(e.get("event") == "reprise" for e in replay["evenements"]),
                     "reprise_non_confirmee"):
            return report
        before = phase("02_audit_avant", "etl.retention_astuce_realtime", [], 300)
        if not check(success(before) and check_audit(before["resultat"]), "audit_initial_non_conforme"):
            return report
        wait = cooldown_seconds(root, utc_now())
        report["attente_inter_execution_s"] = wait
        if wait:
            emit("attente", secondes=wait, motif="respect_intervalles_API")
            sleep(wait)
        # Bornes : 1 a 60 cycles; 10 min de marge pour HTTP, transformation et SQL.
        live = phase("03_collecte_etl", "etl.run_astuce_realtime",
                     ["--cycles", str(cycles)], cycles*60+600, True)
        summary = summarize(live["evenements"], cycles)
        report["collecte"] = summary
        check(success(live), "pipeline_non_termine")
        report["anomalies"].extend(summary["anomalies"])
        if live["code_retour"] == 130:
            report["statut"] = "interrompu"
            return report
        # Audit meme en cas d'echec du pipeline, sans relancer les API.
        after = phase("04_audit_apres", "etl.retention_astuce_realtime", [], 300)
        if check(success(after) and check_audit(after["resultat"]), "audit_final_non_conforme"):
            delta = audit_delta(before["resultat"], after["resultat"])
            report["croissance"] = delta
            check(delta["collectes"] == summary["requetes_effectuees"], "ecart_journal_vers_postgresql")
            check(delta["lignes_postgresql"]["collection_metadata"] == delta["collectes"],
                  "ecart_metadata_postgresql")
        if report["anomalies"]:
            return report
        if not check(shutil.disk_usage(root).free >= MIN_FREE, "disque_libre_inferieur_15_gio"):
            return report
        agg = phase("05_agregation", "etl.aggregate_astuce_realtime",
                    ["--max-archives", "500"], 600)
        data = agg["resultat"]
        check(success(agg) and data.get("statut") == "agregation_terminee"
              and data.get("volumes_conformes") is True
              and data.get("archives_restantes") == 0 and data.get("purge") is False,
              "agregation_non_confirmee_ou_reste_a_traiter")
        if not report["anomalies"]:
            report["statut"] = "test_valide"
        return report
    except KeyboardInterrupt:
        report["statut"] = "interrompu"
        report["anomalies"].append("interruption_utilisateur")
        return report
    except Exception as exc:
        # Pas de messages potentiellement sensibles (DSN, mot de passe).
        report["anomalies"].append("exception_" + type(exc).__name__)
        return report
    finally:
        if report["statut"] == "en_cours":
            report["statut"] = "test_non_valide"
        report["fin_utc"] = utc_now().isoformat()
        report["disque_libre_gio"] = round(shutil.disk_usage(root).free/1024**3, 2)
        save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/astuce/realtime"))
    parser.add_argument("--gtfs-version", default="25903")
    parser.add_argument("--cycles", type=int, default=6)
    args = parser.parse_args()
    if not 1 <= args.cycles <= 60:
        parser.error("cycles : 1 a 60")
    root = args.root.resolve()
    monitoring = root / "monitoring"
    monitoring.mkdir(parents=True, exist_ok=True)
    from etl.run_astuce_realtime import exclusive
    try:
        # Verrou distinct de celui pris par chaque sous-module.
        # Ne pas lancer les commandes manuelles en parallele du superviseur.
        with exclusive(monitoring):
            folder = monitoring / (utc_now().strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
            folder.mkdir()
            result = supervise(root, args.gtfs_version, args.cycles, folder)
    except OSError:
        emit("erreur", type="verrou_ou_stockage", message="Verifier le disque et les autres superviseurs.")
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)
    print("Rapport :", folder / "rapport.json", flush=True)
    return 0 if result["statut"] == "test_valide" else 130 if result["statut"] == "interrompu" else 1


if __name__ == "__main__":
    raise SystemExit(main())
