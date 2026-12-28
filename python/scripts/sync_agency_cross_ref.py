"""Update vips_policedetachments_agency_id / _nm in agency_cross_refs from the VIPS police detachments.

Police detachments come from the VIPS /codetables endpoint (configuration.policeDetachments)
or from a saved copy of that response.

- Rows whose vips_policedetachments_agency_id exists in VIPS and still describes the same
  detachment (same stored name, or a name matching the agency) keep that id and get the
  current VIPS name in vips_policedetachments_agency_nm.
- BCHP agencies map to the provincial "(P)" detachment and RCMP agencies to the municipal
  "(M)" one when a name has both, e.g. BCHP Squamish -> Squamish (P), RCMP Squamish -> Squamish (M).
  This also corrects an existing id that points at the other one.
- Rows with no id, an id VIPS no longer has, or an id that now names a different detachment
  are matched by name (stored VIPS name, agency name, ICBC detachment name, city). Only
  confident, unambiguous matches are written; the rest are left unchanged and reported.

By default nothing is written. Pass --apply to commit.

Examples:
    python -m python.scripts.sync_agency_cross_ref --input codetables.json
    python -m python.scripts.sync_agency_cross_ref --csv agency_mapping.csv   # review the proposal first
    python -m python.scripts.sync_agency_cross_ref --apply

See sync_ilo_cross_ref.py for the API credentials environment variables.
"""
import argparse
import re
import sys
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple

import sqlalchemy as sa

from python.scripts.sync_ilo_cross_ref import load_codetable_items, similar, tokens, write_csv

GENERIC_TOKENS = {
    'THE', 'OF', 'AND', 'POLICE', 'DEPT', 'DEPARTMENT', 'SERVICE', 'SERVICES', 'RCMP', 'RCM',
    'DETACHMENT', 'DETATCHMENT', 'BCHP', 'PD', 'CITY', 'DISTRICT', 'DIST', 'M', 'P',
}
ACCEPT = 0.85
CITY_CAP = 0.9
AMBIGUITY_MARGIN = 0.05


@dataclass
class Detachment:
    id: int
    name: str


@dataclass
class AgencyRow:
    agency_id: int
    agency_name: Optional[str]
    agency_city: Optional[str]
    icbc_detachment_name: Optional[str]
    icbc_city_name: Optional[str]
    vips_id: Optional[str]
    vips_name: Optional[str]


AGENCY_CSV_COLUMNS = [
    'status', 'note', 'agency_id', 'agency_name', 'agency_city', 'current_vips_id', 'current_vips_name',
    'vips_id', 'vips_name',
]


def agency_csv_row(status: str, row: Optional[AgencyRow], target: Optional[Detachment] = None, note: str = '') -> dict:
    return {'status': status, 'note': note, 'agency_id': row.agency_id if row else '',
            'agency_name': row.agency_name if row else '', 'agency_city': row.agency_city if row else '',
            'current_vips_id': row.vips_id if row else '', 'current_vips_name': row.vips_name if row else '',
            'vips_id': target.id if target else '', 'vips_name': target.name if target else ''}


def core(value: Optional[str]) -> frozenset:
    text = re.sub(r'\([^)]*\)', ' ', value or '')
    found = [t for t in tokens(text) if t not in GENERIC_TOKENS]
    return frozenset(found or tokens(text))


def pair_score(local_value: Optional[str], detachment_name: str) -> float:
    left, right = core(local_value), core(detachment_name)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    score = max(0.9 * len(left & right) / len(left | right), 0.9 * similar(left, right))
    if left < right or right < left:
        score = max(score, 0.75)
    return score


def score(row: AgencyRow, detachment: Detachment, use_stored_name=False) -> float:
    if use_stored_name and row.vips_name and tokens(row.vips_name) == tokens(detachment.name):
        return 1.2  # the previously stored VIPS name is the strongest evidence and splits "(M)"/"(P)" pairs
    names = max(pair_score(row.agency_name, detachment.name),
                pair_score(row.icbc_detachment_name, detachment.name))
    cities = max(pair_score(row.agency_city, detachment.name),
                 pair_score(row.icbc_city_name, detachment.name)) * CITY_CAP
    return max(names, cities)


def best_match(row: AgencyRow, detachments: List[Detachment]) -> Tuple[Optional[Detachment], List[Detachment]]:
    """(match, []) when confident, (None, tied candidates) when ambiguous, (None, []) when none."""
    ranked = sorted(((score(row, d, use_stored_name=True), d) for d in detachments), key=lambda item: (-item[0], item[1].id))
    if not ranked or ranked[0][0] < ACCEPT:
        return None, []
    top = ranked[0][0]
    tied = [d for s, d in ranked if top - s < AMBIGUITY_MARGIN]
    return (ranked[0][1], []) if len(tied) == 1 else (None, tied)


SUFFIX = re.compile(r'^(?P<base>.*?)\s*\((?P<kind>[MP])\)\s*$')
PREFIX_KIND = (('BCHP', 'P'), ('RCMP', 'M'))


def agency_kind(row: AgencyRow) -> Optional[str]:
    """BCHP agencies use the provincial "(P)" detachments, RCMP agencies the municipal "(M)" ones."""
    name = (row.agency_name or '').strip().upper()
    return next((kind for prefix, kind in PREFIX_KIND if name == prefix or name.startswith(prefix + ' ')), None)


def split_suffix(detachment: Detachment) -> Tuple[Optional[str], Optional[str]]:
    found = SUFFIX.match(detachment.name)
    return (' '.join(tokens(found['base'])), found['kind']) if found else (None, None)


def prefer_kind(row: AgencyRow, candidates: List[Detachment]) -> Optional[Detachment]:
    """Pick the (P)/(M) sibling that fits a BCHP/RCMP agency when the candidates differ only by that suffix."""
    kind = agency_kind(row)
    parts = [split_suffix(d) for d in candidates]
    if not kind or any(base is None for base, _ in parts) or len({base for base, _ in parts}) != 1:
        return None
    chosen = [d for d, (_, k) in zip(candidates, parts) if k == kind]
    return chosen[0] if len(chosen) == 1 else None


def prefer_agency_name(row: AgencyRow, candidates: List[Detachment]) -> Optional[Detachment]:
    agency_name = ' '.join(tokens(row.agency_name))
    if not agency_name:
        return None
    ranked = []
    for candidate in candidates:
        base, _ = split_suffix(candidate)
        name = base if base is not None else ' '.join(tokens(candidate.name))
        ranked.append((SequenceMatcher(None, agency_name, name).ratio(), candidate))
    ranked.sort(key=lambda item: (-item[0], item[1].id))
    if ranked[0][0] >= ACCEPT and ranked[0][0] - ranked[1][0] >= AMBIGUITY_MARGIN:
        return ranked[0][1]
    return None


def load_detachments(path: Optional[str]) -> List[Detachment]:
    items = {int(i['identityId']): Detachment(int(i['identityId']), (i.get('identityNm') or '').strip())
             for i in load_codetable_items(path, 'policeDetachments')}
    return list(items.values())


def sync(conn, detachments: List[Detachment], guess_known=False) -> Dict[str, list]:
    report = {k: [] for k in ('refreshed', 'unchanged', 'matched', 'review', 'ambiguous', 'unmatched', 'stale',
                              'only_in_vips')}
    csv_rows: List[dict] = []
    report['csv_rows'] = csv_rows
    if conn.dialect.name == 'postgresql':
        conn.execute(sa.text('LOCK TABLE agency_cross_refs IN SHARE ROW EXCLUSIVE MODE'))
    by_id = {d.id: d for d in detachments}
    rows = [AgencyRow(**r._mapping) for r in conn.execute(sa.text(
        'SELECT agency_id, agency_name, agency_city, icbc_detachment_name, icbc_city_name, '
        'vips_policedetachments_agency_id AS vips_id, vips_policedetachments_agency_nm AS vips_name '
        'FROM agency_cross_refs ORDER BY agency_id'))]
    ambiguous_rows = []

    for row in rows:
        current = int(row.vips_id) if row.vips_id and str(row.vips_id).strip().isdigit() else None
        target = by_id.get(current)
        label = f'{row.agency_id} {row.agency_name!r}'
        stale_note = ''
        if target is not None:
            siblings = [d for d in detachments if split_suffix(d)[0] is not None
                        and split_suffix(d)[0] == split_suffix(target)[0]]
            preferred = prefer_kind(row, siblings) if len(siblings) > 1 else None
            if preferred is not None and preferred.id != target.id:
                kind = agency_kind(row)
                report['refreshed'].append(f'{label}: {row.vips_name!r} -> {preferred.name!r}')
                csv_rows.append(agency_csv_row('updated', row, preferred, f'{row.agency_name.split()[0]} agencies use ({kind})'))
                conn.execute(sa.text(
                    'UPDATE agency_cross_refs SET vips_policedetachments_agency_id = :i, '
                    'vips_policedetachments_agency_nm = :n WHERE agency_id = :a'),
                    {'i': str(preferred.id), 'n': preferred.name, 'a': row.agency_id})
                continue
        same_name = target is not None and tokens(row.vips_name) == tokens(target.name)
        if target is not None and (same_name or score(row, target) >= ACCEPT):
            if row.vips_name == target.name:
                report['unchanged'].append(label)
                csv_rows.append(agency_csv_row('unchanged', row, target))
                continue
            report['refreshed'].append(f'{label}: {row.vips_name!r} -> {target.name!r}')
            csv_rows.append(agency_csv_row('updated', row, target, 'VIPS name refreshed'))
        else:
            # The stored id is missing, gone, or now names a different detachment
            # (VIPS ids differ between environments): look for the right one by name.
            if current is not None:
                found = f'VIPS {current} is {target.name!r}' if target else f'VIPS {current} not found'
                report['stale'].append(f'{label}: stored {row.vips_name!r}, {found}')
                stale_note = f'stored id no longer valid ({found})'
            target, tied = best_match(row, detachments)
            by_kind = prefer_kind(row, tied) if tied else None
            if by_kind is not None:
                target, tied, stale_note = by_kind, [], (stale_note + '; ' if stale_note else '') + \
                    f'{agency_kind(row)} agencies use ({split_suffix(by_kind)[1]}) detachments'
            elif tied:
                preferred = prefer_agency_name(row, tied)
                if preferred is not None:
                    target, tied = preferred, []
                    stale_note = (stale_note + '; ' if stale_note else '') + 'closest agency name'
            stored_name_exists = any(tokens(row.vips_name) == tokens(d.name) for d in detachments)
            if target is not None and not by_kind and row.vips_name and not stored_name_exists and not guess_known:
                # The row had a deliberate mapping (e.g. BCHP -> a traffic services unit) that
                # VIPS no longer lists by that name; a name guess could point it somewhere else.
                report['review'].append(f'{label}: stored {row.vips_name!r}; suggested VIPS {target.id} {target.name!r}')
                csv_rows.append(agency_csv_row(
                    'review', row, target, 'suggestion only, not applied; stored VIPS name gone from VIPS'))
                continue
            if target is None:
                if tied:
                    ambiguous_rows.append((row, tied, stale_note))
                else:
                    report['unmatched'].append(label)
                    csv_rows.append(agency_csv_row('no match', row, None, stale_note))
                continue
            report['matched'].append(f'{label} -> VIPS {target.id} {target.name!r}')
            csv_rows.append(agency_csv_row('updated' if row.vips_id else 'new', row, target,
                                           stale_note or 'matched by name'))
        conn.execute(sa.text(
            'UPDATE agency_cross_refs SET vips_policedetachments_agency_id = :i, '
            'vips_policedetachments_agency_nm = :n WHERE agency_id = :a'),
            {'i': str(target.id), 'n': target.name, 'a': row.agency_id})

    linked = {}
    for record in conn.execute(sa.text(
            'SELECT agency_id, vips_policedetachments_agency_id FROM agency_cross_refs')):
        value = record.vips_policedetachments_agency_id
        if value and str(value).strip().isdigit():
            linked.setdefault(int(value), set()).add(record.agency_id)
    while ambiguous_rows:
        proposals = {}
        for row, tied, stale_note in ambiguous_rows:
            unused = [d for d in tied if not (linked.get(d.id, set()) - {row.agency_id})]
            if len(unused) == 1:
                proposals.setdefault(unused[0].id, []).append((row, unused[0], stale_note))
        resolved = set()
        for candidates in proposals.values():
            if len(candidates) != 1:
                continue
            row, target, stale_note = candidates[0]
            label = f'{row.agency_id} {row.agency_name!r}'
            stored_name_exists = any(tokens(row.vips_name) == tokens(d.name) for d in detachments)
            if row.vips_name and not stored_name_exists and not guess_known:
                report['review'].append(f'{label}: stored {row.vips_name!r}; suggested VIPS {target.id} {target.name!r}')
                csv_rows.append(agency_csv_row(
                    'review', row, target, 'suggestion only, not applied; stored VIPS name gone from VIPS'))
            else:
                report['matched'].append(f'{label} -> VIPS {target.id} {target.name!r}')
                csv_rows.append(agency_csv_row('updated' if row.vips_id else 'new', row, target,
                                               (stale_note + '; ' if stale_note else '') +
                                               'only unused ambiguous candidate'))
                conn.execute(sa.text(
                    'UPDATE agency_cross_refs SET vips_policedetachments_agency_id = :i, '
                    'vips_policedetachments_agency_nm = :n WHERE agency_id = :a'),
                    {'i': str(target.id), 'n': target.name, 'a': row.agency_id})
                if row.vips_id and str(row.vips_id).strip().isdigit():
                    linked.get(int(row.vips_id), set()).discard(row.agency_id)
                linked.setdefault(target.id, set()).add(row.agency_id)
            resolved.add(row.agency_id)
        if not resolved:
            break
        ambiguous_rows = [item for item in ambiguous_rows if item[0].agency_id not in resolved]
    for row, tied, stale_note in ambiguous_rows:
        names = ', '.join(f'{d.id} {d.name!r}' for d in tied)
        report['ambiguous'].append(f'{row.agency_id} {row.agency_name!r} -> {names}')
        csv_rows.extend(agency_csv_row('ambiguous', row, d, stale_note) for d in tied)
    csv_rows.sort(key=lambda item: item['agency_id'])
    reported_ids = {row['vips_id'] for row in csv_rows if row['vips_id'] != ''}
    reported_ids.update(vips_id for vips_id, agencies in linked.items() if agencies)
    for detachment in detachments:
        if detachment.id not in reported_ids:
            report['only_in_vips'].append(f'VIPS {detachment.id} {detachment.name!r}')
            csv_rows.append(agency_csv_row('Only in VIPS', None, detachment))
    return report


def print_report(report: Dict[str, list], verbose: bool):
    titles = {
        'refreshed': 'Existing ids, name refreshed', 'unchanged': 'Already up to date',
        'stale': 'Ids no longer in VIPS', 'matched': 'Newly matched by name',
        'review': 'Stored name gone from VIPS, suggestion only (use --guess-known to apply)',
        'ambiguous': 'Ambiguous (skipped, review manually)', 'unmatched': 'No VIPS match found (unchanged)',
        'only_in_vips': 'Only in VIPS',
    }
    for key, title in titles.items():
        print(f'{title}: {len(report[key])}')
        if verbose or key not in ('unchanged',):
            for line in report[key]:
                print(f'    {line}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--input', help='Saved /codetables JSON response (default: fetch from the VIPS API)')
    parser.add_argument('--database-uri', help='SQLAlchemy URI (default: form handler Config.DATABASE_URI)')
    parser.add_argument('--apply', action='store_true', help='Commit the changes (default: dry run)')
    parser.add_argument('--guess-known', action='store_true',
                        help='Also apply name-based suggestions to rows whose stored VIPS name no longer exists')
    parser.add_argument('--csv', metavar='PATH',
                        help='Write the proposed mapping (status per row) to this CSV file; works in dry-run mode')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args(argv)

    uri = args.database_uri
    if not uri:
        from python.form_handler.config import Config
        uri = Config.DATABASE_URI
    detachments = load_detachments(args.input)
    print(f'VIPS police detachments: {len(detachments)}')

    with sa.create_engine(uri).connect() as conn:
        transaction = conn.begin()
        try:
            report = sync(conn, detachments, guess_known=args.guess_known)
            if args.csv:
                write_csv(args.csv, AGENCY_CSV_COLUMNS, report['csv_rows'])
                print(f'Proposed mapping written to {args.csv}')
            print_report(report, args.verbose)
            if args.apply:
                transaction.commit()
                print('Changes committed.')
            else:
                transaction.rollback()
                print('Dry run: nothing written. Re-run with --apply to commit.')
        except Exception:
            transaction.rollback()
            raise
    return 0


if __name__ == '__main__':
    sys.exit(main())
