"""Pipeline GTFS-RT incrémental, exécution bornée et reprise après interruption."""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import requests
from collecte.astuce_realtime_collector import SOURCES, MIN_FREE, collect_one
from transform.clean_astuce_realtime import VERSION, run, reference_from_db
from chargement.load_astuce_realtime import load

INTERVALS = {s: 60 if s.startswith('positions_') else 300 for s in SOURCES}
CHUNK_LINES = 6


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), ensure_ascii=False), flush=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def exclusive(root):
    """Verrou OS libéré même si le processus s'arrête brutalement."""
    path = root / 'pipeline.lock'
    with path.open('a+b') as f:
        if f.tell() == 0:
            f.write(b'0')
            f.flush()
        f.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def check_space(root):
    if shutil.disk_usage(root).free < MIN_FREE:
        raise RuntimeError('Arret preventif : moins de 15 Gio libres sur le disque du projet')


def checkpoint_path(root):
    return root / 'state' / 'pipeline_checkpoint.json'


def read_state(root, version, ref_sha):
    path = checkpoint_path(root)
    identity = dict(format=1, transformation_version=VERSION, gtfs_version=version, gtfs_sha256=ref_sha)
    if not path.exists():
        return dict(**identity, days={})
    state = json.loads(path.read_text(encoding='utf-8'))
    if any(state.get(k) != v for k, v in identity.items()) or not isinstance(state.get('days'), dict):
        raise ValueError('Checkpoint incompatible avec ce referentiel ou cette version')
    return state


def write_state(root, state):
    path = checkpoint_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.checkpoint-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def pending(root, version, ref, ref_sha, *, transformer=run, loader=load):
    """Rejoue les journaux non confirmés, par petits lots, sans effacer les sources."""
    state = read_state(root, version, ref_sha)
    journals = sorted((root / 'journal').glob('????-??-??.jsonl'))
    if set(state['days']) - {p.stem for p in journals}:
        raise ValueError('Journal deja traite manquant : aucune purge ne doit etre active')
    totals = dict(lots=0, collectes=0, lignes_verifiees=0, nouvelles_lignes=0)
    for path in journals:
        day = date.fromisoformat(path.stem).isoformat()
        content = path.read_bytes()
        previous = state['days'].get(day, dict(offset=0, prefix_sha256=sha(b'')))
        offset = previous['offset']
        if type(offset) is not int or not 0 <= offset <= len(content) or sha(content[:offset]) != previous['prefix_sha256']:
            raise ValueError('Journal modifie ou tronque depuis le checkpoint : ' + day)
        if offset and content[offset-1:offset] != b'\n':
            raise ValueError('Checkpoint non aligne sur une ligne : ' + day)
        remainder = content[offset:]
        if remainder and not remainder.endswith(b'\n'):
            raise ValueError('Journal incomplet : ' + day)
        lines = remainder.splitlines(keepends=True)
        for start in range(0, len(lines), CHUNK_LINES):
            check_space(root)
            chunk_lines = lines[start:start+CHUNK_LINES]
            chunk = b''.join(chunk_lines)
            report, target = transformer(root, day, version, ref, ref_sha, content=chunk)
            result = loader(target)
            if (result.get('statut') != 'lot_charge' or result.get('batch_id') != report['batch_id']
                    or result.get('lignes_verifiees') != sum(report['rows'].values())):
                raise RuntimeError('Chargement non confirme : checkpoint inchange')
            offset += len(chunk)
            state['days'][day] = dict(offset=offset, prefix_sha256=sha(content[:offset]), batch_id=report['batch_id'])
            write_state(root, state)
            totals['lots'] += 1
            totals['collectes'] += len(chunk_lines)
            for k in ('lignes_verifiees', 'nouvelles_lignes'):
                totals[k] += result[k]
            emit('lot_confirme', jour=day, batch_id=report['batch_id'], collectes=len(chunk_lines), nouvelles_lignes=result['nouvelles_lignes'], offset=offset)
    return totals


def cycle_sources(index):
    return [s for s in SOURCES if s.startswith('positions_') or index % 5 == 0]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path('data/astuce/realtime'))
    p.add_argument('--gtfs-version', default='25903')
    p.add_argument('--cycles', type=int, default=1, help='1 a 60 cycles; pause cible 60 secondes')
    p.add_argument('--replay-only', action='store_true', help='Traiter les journaux existants sans appeler les API')
    a = p.parse_args()
    if not 1 <= a.cycles <= 60:
        p.error('cycles : 1 a 60')
    root = a.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive(root):
            check_space(root)
            ref, ref_sha = reference_from_db(a.gtfs_version)
            emit('reprise', **pending(root, a.gtfs_version, ref, ref_sha))
            if a.replay_only:
                return 0
            last = {}
            failures = 0
            with requests.Session() as session:
                session.headers['User-Agent'] = 'RIVEO-student-project/1.0'
                for i in range(a.cycles):
                    tick = time.monotonic()
                    sources = cycle_sources(i)
                    for source in sources:
                        check_space(root)
                        # Ne pas rattraper les retards par des rafales de requêtes.
                        if source in last:
                            time.sleep(max(0, last[source] + INTERVALS[source] - time.monotonic()))
                        last[source] = time.monotonic()
                        record = collect_one(session, root, source)
                        failures += int(record['status'] not in ('ok', 'empty'))
                        emit('collecte', source=source, statut=record['status'], entites=record.get('entities'), age=record.get('feed_age_seconds'))
                    result = pending(root, a.gtfs_version, ref, ref_sha)
                    emit('cycle', numero=i+1, requetes=len(sources), erreurs_cumulees=failures, disque_libre_gio=round(shutil.disk_usage(root).free/1024**3, 2), **result)
                    if i+1 < a.cycles:
                        time.sleep(max(0, 60 - (time.monotonic() - tick)))
            return int(bool(failures))
    except KeyboardInterrupt:
        emit('interruption', message='Reprise au prochain lancement depuis le dernier checkpoint confirme')
        return 130
    except Exception as exc:
        emit('erreur', type=type(exc).__name__, message=str(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
