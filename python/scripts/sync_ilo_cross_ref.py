"""Synchronize impound_lot_operator and ilo_cross_ref with the VIPS impound lot operators.

Operators are read from the VIPS /codetables endpoint (configuration.impoundLotOperators)
or from a saved copy of that response. Each VIPS operator is paired with a local
impound_lot_operator using fuzzy name matching, confirmed by phone number, street
address or city. Matched operators get their ilo_cross_ref row (re)written and their local
data refreshed; unmatched VIPS operators are created locally. All text columns of
impound_lot_operator are stored in upper case.

By default nothing is written: the report is printed and the transaction rolled back.
Pass --apply to commit.

Examples:
    python -m python.scripts.sync_ilo_cross_ref --input codetables.json
    python -m python.scripts.sync_ilo_cross_ref --csv ilo_mapping.csv   # review the proposal first
    python -m python.scripts.sync_ilo_cross_ref --apply

API access (when --input is not given) uses OAuth2 client credentials from the
environment: VIPS_API_ROOT_URL, VIPS_TOKEN_URL, VIPS_CLIENT_ID, VIPS_CLIENT_SECRET.
The database comes from --database-uri or the form handler Config.DATABASE_URI.
"""
import argparse
import csv
import json
import logging
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Dict, List, Optional, Set, Tuple

import sqlalchemy as sa

LOCAL_TEXT_COLUMNS = ('name', 'name_print', 'lot_address', 'city', 'phone')
VIPS_COLUMNS = (
    'vips_legal_name', 'vips_business_name', 'vips_address_first_line',
    'vips_address_second_line', 'vips_address_third_line', 'vips_city',
    'vips_province_code', 'vips_postal_code', 'vips_phone_numbers', 'vips_fax_numbers',
)

# Words that carry no identity, so "Arrowsmith Auto & Towing" == "ARROWSMITH TOWING".
GENERIC_TOKENS = {
    'A', 'AND', 'THE', 'OF', 'LTD', 'LIMITED', 'INC', 'INCORPORATED', 'CORP', 'CORPORATION',
    'CO', 'COMPANY', 'LP', 'DBA', 'BC', 'ENTERPRISES', 'ENTERPRISE', 'SERVICE', 'SERVICES',
    'SALES', 'AUTO', 'AUTOMOTIVE', 'AUTOBODY', 'BODY', 'TRUCK', 'TRUCKING',
}
# Industry words: useful for scoring but not enough to say two operators are the same.
INDUSTRY_TOKENS = {
    'TOW', 'TOWS', 'TOWING', 'TOWAGE', 'RECOVERY', 'WRECKING', 'WRECKERS', 'SALVAGE',
    'GARAGE', 'REPAIR', 'REPAIRS', 'MOTORS', 'HEAVY', 'DUTY', 'TRANSPORT', 'IMPOUND',
    'IMPOUNDMENT', 'STORAGE', 'LOT', 'COLLISION', 'AUTOMOBILE', 'PARKING', 'SHELL',
}

ACCEPT_NAME_ONLY = 0.9
ACCEPT_NAME_WITH_CONFIRMATION = 0.6
ACCEPT_NAME_WITH_CITY = 0.8
AMBIGUITY_MARGIN = 0.05


@lru_cache(maxsize=None)
def tokens(value: Optional[str]) -> Tuple[str, ...]:
    text = (value or '').upper().replace('&', ' AND ')
    return tuple(re.sub(r'[^A-Z0-9]+', ' ', text).split())


@lru_cache(maxsize=None)
def name_variants(value: Optional[str]) -> Tuple[Tuple[str, float], ...]:
    """Comparable forms of a name with the highest score each may reach.

    The full name and the name without "(...)" qualifiers can reach 1.0. The parts of
    "A // B" or "A DBA B" names are capped so they need phone/address confirmation.
    """
    if not value or not value.strip():
        return ()
    variants = {value: 1.0}
    stripped = re.sub(r'\([^)]*\)', ' ', value).strip()
    if stripped and tokens(stripped):
        variants.setdefault(stripped, 1.0)
    for part in re.split(r'\s*/+\s*|\s+DBA\s+', stripped, flags=re.I):
        if len(re.split(r'\s*/+\s*|\s+DBA\s+', stripped, flags=re.I)) > 1 and tokens(part):
            variants.setdefault(part, 0.85)
    return tuple(variants.items())


@lru_cache(maxsize=None)
def core_tokens(value: str) -> frozenset:
    all_tokens = tokens(value)
    core = {t for t in all_tokens if t not in GENERIC_TOKENS}
    return frozenset(core or all_tokens)


def distinctive_tokens(core) -> frozenset:
    return frozenset(t for t in core if t not in INDUSTRY_TOKENS)


def similar(left, right) -> float:
    if not any(a[:3] == b[:3] for a in left for b in right):
        return 0.0
    return SequenceMatcher(None, ' '.join(sorted(left)), ' '.join(sorted(right))).ratio()


def name_score(local_name: Optional[str], vips_names: List[Optional[str]]) -> float:
    best = 0.0
    for local_variant, local_cap in name_variants(local_name):
        local_core = core_tokens(local_variant)
        local_distinct = distinctive_tokens(local_core)
        for vips_name in vips_names:
            for vips_variant, vips_cap in name_variants(vips_name):
                cap = min(local_cap, vips_cap)
                if tokens(local_variant) == tokens(vips_variant):
                    best = max(best, cap)
                    continue
                vips_core = core_tokens(vips_variant)
                if not local_core or not vips_core:
                    continue
                if local_core == vips_core:
                    score = 0.95
                else:
                    union = local_core | vips_core
                    score = max(0.9 * len(local_core & vips_core) / len(union),
                                0.9 * similar(local_core, vips_core))
                    smaller, larger = sorted((local_core, vips_core), key=len)
                    if distinctive_tokens(smaller) and smaller <= larger:
                        score = max(score, 0.75)
                vips_distinct = distinctive_tokens(vips_core)
                if local_distinct and vips_distinct and not (local_distinct & vips_distinct):
                    # "A1 TOWING" vs "A2 TOWING" look alike but are different operators;
                    # spelling variants (Abottsford/Abbotsford) are still accepted.
                    if similar(local_distinct, vips_distinct) < 0.85:
                        score = min(score, 0.3)
                best = max(best, min(score, cap))
    return best


def phone_keys(*values) -> Set[str]:
    keys = set()
    for value in values:
        for item in (value if isinstance(value, (list, tuple)) else [value]):
            digits = re.sub(r'\D', '', str(item or ''))
            if len(digits) >= 10:
                keys.add(digits[-10:])
    return keys


def address_key(value: Optional[str]) -> Optional[Tuple[str, str]]:
    """(street number, first street word) from a free-text address line."""
    found = [t for t in tokens(value) if t not in {'UNIT', 'SUITE', 'STE', 'APT', 'PO', 'BOX'}]
    for index, token in enumerate(found[:-1]):
        if token.isdigit() and len(token) >= 2:
            following = next((t for t in found[index + 1:] if not t.isdigit()), None)
            if following:
                return token, following[:4]
    return None


def city_key(value: Optional[str]) -> str:
    return ' '.join(tokens(value))


@dataclass
class VipsOperator:
    identity_id: int
    legal_name: Optional[str]
    business_name: Optional[str]
    address_lines: List[Optional[str]]
    city: Optional[str]
    province_code: Optional[str]
    postal_code: Optional[str]
    phone_numbers: List[str]
    fax_numbers: List[str]

    @classmethod
    def from_api(cls, item: dict) -> 'VipsOperator':
        return cls(
            identity_id=int(item['identityId']),
            legal_name=item.get('legalNm'),
            business_name=item.get('businessNm'),
            address_lines=[item.get('addressFirstLineTxt'), item.get('addressSecondLineTxt'),
                           item.get('addressThirdLineTxt')],
            city=item.get('cityNm'),
            province_code=item.get('provinceCd'),
            postal_code=item.get('postalCodeTxt'),
            phone_numbers=list(item.get('phoneNumbers') or []),
            fax_numbers=list(item.get('faxNumbers') or []),
        )

    @property
    def display_name(self) -> str:
        return (self.business_name or self.legal_name or '').strip()

    def crossref_values(self) -> dict:
        return {
            'vips_impound_lot_operator_id': self.identity_id,
            'vips_legal_name': self.legal_name,
            'vips_business_name': self.business_name,
            'vips_address_first_line': self.address_lines[0],
            'vips_address_second_line': self.address_lines[1],
            'vips_address_third_line': self.address_lines[2],
            'vips_city': self.city,
            'vips_province_code': self.province_code,
            'vips_postal_code': self.postal_code,
            'vips_phone_numbers': self.phone_numbers,
            'vips_fax_numbers': self.fax_numbers,
        }

    def local_values(self) -> dict:
        """Values for impound_lot_operator; empty VIPS values are omitted so they never blank local data."""
        phone = ''
        for key in phone_keys(self.phone_numbers):
            phone = f'{key[:3]}-{key[3:6]}-{key[6:]}'
            break
        values = {
            'name': self.display_name,
            'name_print': self.display_name,
            'lot_address': ', '.join(line.strip() for line in self.address_lines if line and line.strip()),
            'city': (self.city or '').strip(),
            'phone': phone,
        }
        return {k: v.upper() for k, v in values.items() if v}


@dataclass
class LocalOperator:
    id: int
    name: Optional[str]
    name_print: Optional[str]
    lot_address: Optional[str]
    city: Optional[str]
    phone: Optional[str]


@dataclass
class Match:
    local: LocalOperator
    vips: VipsOperator
    name: float
    phone: bool
    address: bool
    city: bool

    @property
    def rank(self) -> float:
        return self.name + 0.3 * self.phone + 0.3 * self.address + 0.1 * self.city

    @property
    def reason(self) -> str:
        parts = [f'name {self.name:.2f}']
        parts += [label for label, hit in (('phone', self.phone), ('address', self.address),
                                           ('city', self.city)) if hit]
        return ', '.join(parts)


def evaluate(local: LocalOperator, vips: VipsOperator) -> Optional[Match]:
    vips_phones = phone_keys(vips.phone_numbers, vips.fax_numbers)
    vips_addresses = {address_key(line) for line in vips.address_lines} - {None}
    match = Match(
        local=local,
        vips=vips,
        name=name_score(local.name, [vips.business_name, vips.legal_name]),
        phone=bool(phone_keys(local.phone) & vips_phones),
        address=address_key(local.lot_address) in vips_addresses and address_key(local.lot_address) is not None,
        city=bool(city_key(local.city)) and city_key(local.city) == city_key(vips.city),
    )
    confirmed = match.phone or match.address
    accepted = (
        match.name >= ACCEPT_NAME_ONLY
        or (match.name >= ACCEPT_NAME_WITH_CONFIRMATION and confirmed)
        or (match.name >= ACCEPT_NAME_WITH_CITY and match.city)
        or (match.phone and match.address and match.name >= 0.3)
    )
    return match if accepted else None


@dataclass
class MatchResult:
    matches: List[Match] = field(default_factory=list)
    ambiguous: List[Tuple[Match, Match]] = field(default_factory=list)
    blocked_vips_ids: Set[int] = field(default_factory=set)


def match_operators(locals_: List[LocalOperator], vips_operators: List[VipsOperator]) -> MatchResult:
    """One-to-one pairing, best score first. Pairs with a near-equal competitor are reported, not applied."""
    candidates = [m for local in locals_ for vips in vips_operators if (m := evaluate(local, vips))]
    candidates.sort(key=lambda m: (-m.rank, m.local.id, m.vips.identity_id))
    result = MatchResult()
    used_local: Set[int] = set()
    used_vips: Set[int] = set()
    for candidate in candidates:
        if candidate.local.id in used_local or candidate.vips.identity_id in used_vips:
            continue
        rival = next((o for o in candidates if o is not candidate
                      and (o.local.id == candidate.local.id) != (o.vips.identity_id == candidate.vips.identity_id)
                      and o.local.id not in used_local and o.vips.identity_id not in used_vips
                      and candidate.rank - o.rank < AMBIGUITY_MARGIN), None)
        used_local.add(candidate.local.id)
        used_vips.add(candidate.vips.identity_id)
        if rival:
            result.ambiguous.append((candidate, rival))
            result.blocked_vips_ids.add(candidate.vips.identity_id)
        else:
            result.matches.append(candidate)
    return result


def load_codetable_items(path: Optional[str], key: str) -> List[dict]:
    """Items of one /codetables list, from a saved response or the API."""
    if path:
        with open(path, encoding='utf-8') as handle:
            payload = json.load(handle)
    else:
        payload = fetch_codetables()
    items = payload if isinstance(payload, list) else payload.get('configuration', payload).get(key)
    if not items:
        raise SystemExit(f'No {key} found in the VIPS data')
    return items


def load_vips_operators(path: Optional[str]) -> List[VipsOperator]:
    operators = {}
    for item in load_codetable_items(path, 'impoundLotOperators'):
        operator = VipsOperator.from_api(item)
        operators[operator.identity_id] = operator
    return list(operators.values())


def fetch_codetables() -> dict:
    import requests

    missing = [n for n in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET')
               if not os.getenv(n)]
    if missing:
        raise SystemExit(f'Set {", ".join(missing)} or pass --input <codetables.json>')
    token = requests.post(
        os.environ['VIPS_TOKEN_URL'],
        data={'grant_type': 'client_credentials'},
        auth=(os.environ['VIPS_CLIENT_ID'], os.environ['VIPS_CLIENT_SECRET']),
        timeout=60,
    )
    token.raise_for_status()
    response = requests.get(
        os.environ['VIPS_API_ROOT_URL'].rstrip('/') + '/codetables',
        headers={'Authorization': f'Bearer {token.json()["access_token"]}',
                 'X-Correlation-ID': str(uuid.uuid4())},
        timeout=120,
    )
    response.raise_for_status()
    return response.json()


ILO_CSV_COLUMNS = [
    'status', 'note',
    'local_id', 'local_name', 'local_address', 'local_city', 'local_phone',
    'vips_id', 'vips_business_name', 'vips_legal_name', 'vips_address', 'vips_city', 'vips_phone',
]


def write_csv(path: str, columns: List[str], rows: List[dict]):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def ilo_csv_row(status: str, local: Optional[LocalOperator] = None, vips: Optional[VipsOperator] = None,
                note: str = '') -> dict:
    row = {'status': status, 'note': note}
    if local:
        row.update(local_id=local.id, local_name=local.name, local_address=local.lot_address,
                   local_city=local.city, local_phone=local.phone)
    if vips:
        row.update(vips_id=vips.identity_id, vips_business_name=vips.business_name,
                   vips_legal_name=vips.legal_name,
                   vips_address=', '.join(l.strip() for l in vips.address_lines if l and l.strip()),
                   vips_city=vips.city, vips_phone='; '.join(vips.phone_numbers))
    return row


def sync(conn, vips_operators: List[VipsOperator], create_missing=True, refresh_local=True) -> Dict[str, list]:
    """Apply the synchronization on an open connection/transaction and return a report."""
    report = {k: [] for k in ('existing', 'matched', 'created', 'ambiguous', 'stale', 'unmatched_local')}
    csv_rows: List[dict] = []
    report['csv_rows'] = csv_rows
    if conn.dialect.name == 'postgresql':
        conn.execute(sa.text('LOCK TABLE impound_lot_operator, ilo_cross_ref IN SHARE ROW EXCLUSIVE MODE'))

    locals_ = [LocalOperator(**row._mapping) for row in conn.execute(sa.text(
        'SELECT id, name, name_print, lot_address, city, phone FROM impound_lot_operator ORDER BY id'))]
    mapped = {row.impound_lot_operator_id: row.vips_impound_lot_operator_id for row in conn.execute(sa.text(
        'SELECT impound_lot_operator_id, vips_impound_lot_operator_id FROM ilo_cross_ref'))}
    vips_by_id = {v.identity_id: v for v in vips_operators}
    local_by_id = {l.id: l for l in locals_}

    pairs: List[Tuple[int, VipsOperator]] = []
    claimed_vips: Set[int] = set()
    for local_id, vips_id in mapped.items():
        if vips_id in vips_by_id and vips_id not in claimed_vips:
            pairs.append((local_id, vips_by_id[vips_id]))
            claimed_vips.add(vips_id)
            report['existing'].append(f'{local_id} -> VIPS {vips_id}')
            csv_rows.append(ilo_csv_row('updated', local_by_id[local_id], vips_by_id[vips_id], 'existing mapping refreshed'))
        else:
            csv_rows.append(ilo_csv_row('stale', local_by_id.get(local_id), None,
                                        f'mapped VIPS id {vips_id} no longer in VIPS'))
            report['stale'].append(f'local {local_id}: VIPS {vips_id} not in VIPS data (left unchanged)')

    open_locals = [l for l in locals_ if l.id not in mapped]
    open_vips = [v for v in vips_operators if v.identity_id not in claimed_vips]
    result = match_operators(open_locals, open_vips)
    for m in result.matches:
        pairs.append((m.local.id, m.vips))
        claimed_vips.add(m.vips.identity_id)
        report['matched'].append(f'{m.local.id} {m.local.name!r} -> VIPS {m.vips.identity_id} '
                                 f'{m.vips.display_name!r} ({m.reason})')
        csv_rows.append(ilo_csv_row('new mapping', m.local, m.vips, m.reason))
    seen_ambiguous = set()
    for chosen, rival in result.ambiguous:
        for candidate in (chosen, rival):
            key = (candidate.local.id, candidate.vips.identity_id)
            if key not in seen_ambiguous:
                seen_ambiguous.add(key)
                csv_rows.append(ilo_csv_row('ambiguous', candidate.local, candidate.vips, candidate.reason))
        report['ambiguous'].append(
            f'local {chosen.local.id} {chosen.local.name!r} / VIPS {chosen.vips.identity_id} '
            f'{chosen.vips.display_name!r} ({chosen.reason}) competes with local {rival.local.id} '
            f'{rival.local.name!r} / VIPS {rival.vips.identity_id} {rival.vips.display_name!r} ({rival.reason})')
    matched_local_ids = {local_id for local_id, _ in pairs}
    blocked_local_ids = {c.local.id for c, _ in result.ambiguous}
    report['unmatched_local'] = [f'{l.id} {l.name!r}' for l in locals_
                                 if l.id not in matched_local_ids and l.id not in blocked_local_ids]
    csv_rows.extend(ilo_csv_row('no match', l) for l in locals_
                    if l.id not in matched_local_ids and l.id not in blocked_local_ids and l.id not in mapped)
    claimed_vips |= result.blocked_vips_ids

    if not create_missing:
        csv_rows.extend(ilo_csv_row('no match', None, v, 'VIPS operator without local match (--no-create)')
                        for v in vips_operators if v.identity_id not in claimed_vips)
    if create_missing:
        for vips in vips_operators:
            if vips.identity_id in claimed_vips:
                continue
            values = vips.local_values()
            row = conn.execute(sa.text(
                'INSERT INTO impound_lot_operator (name, name_print, lot_address, city, phone) '
                'VALUES (:name, :name_print, :lot_address, :city, :phone) RETURNING id'),
                {c: values.get(c, '') for c in LOCAL_TEXT_COLUMNS}).one()
            pairs.append((row.id, vips))
            csv_rows.append(ilo_csv_row('new operator', None, vips, 'no local match; local operator created'))
            report['created'].append(f'{row.id} {values.get("name")!r} <- VIPS {vips.identity_id}')

    for local_id, vips in pairs:
        write_crossref(conn, local_id, vips)
        values = vips.local_values() if refresh_local else {}
        if values:
            assignments = ', '.join(f'{c} = :{c}' for c in values)
            conn.execute(sa.text(f'UPDATE impound_lot_operator SET {assignments} WHERE id = :id'),
                         {**values, 'id': local_id})

    conn.execute(sa.text('UPDATE impound_lot_operator SET ' + ', '.join(
        f'{c} = UPPER({c})' for c in LOCAL_TEXT_COLUMNS)))
    return report


def write_crossref(conn, local_id: int, vips: VipsOperator):
    values = vips.crossref_values()
    columns = ['impound_lot_operator_id', *values]
    json_cast = conn.dialect.name == 'postgresql'
    placeholders = [':impound_lot_operator_id'] + [
        f'CAST(:{c} AS JSON)' if json_cast and c.endswith('_numbers') else f':{c}' for c in values]
    params = {'impound_lot_operator_id': local_id,
              **{c: json.dumps(v) if c.endswith('_numbers') else v for c, v in values.items()}}
    updates = ', '.join(f'{c} = EXCLUDED.{c}' for c in values)
    conn.execute(sa.text(
        f'INSERT INTO ilo_cross_ref ({", ".join(columns)}) VALUES ({", ".join(placeholders)}) '
        f'ON CONFLICT (impound_lot_operator_id) DO UPDATE SET {updates}'), params)


def print_report(report: Dict[str, list], verbose: bool):
    titles = {
        'existing': 'Existing mappings refreshed', 'matched': 'New matches',
        'created': 'Local operators created', 'ambiguous': 'Ambiguous (skipped, review manually)',
        'stale': 'Mappings whose VIPS operator no longer exists', 'unmatched_local': 'Local operators with no VIPS match',
    }
    for key, title in titles.items():
        print(f'{title}: {len(report[key])}')
        if verbose or key in ('ambiguous', 'stale', 'matched'):
            for line in report[key]:
                print(f'    {line}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--input', help='Saved /codetables JSON response (default: fetch from the VIPS API)')
    parser.add_argument('--database-uri', help='SQLAlchemy URI (default: form handler Config.DATABASE_URI)')
    parser.add_argument('--apply', action='store_true', help='Commit the changes (default: dry run)')
    parser.add_argument('--no-create', action='store_true', help='Do not create local rows for unmatched VIPS operators')
    parser.add_argument('--keep-local-data', action='store_true',
                        help='Only write ilo_cross_ref; do not refresh impound_lot_operator from VIPS')
    parser.add_argument('--csv', metavar='PATH',
                        help='Write the proposed mapping (status per row) to this CSV file; works in dry-run mode')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')

    uri = args.database_uri
    if not uri:
        from python.form_handler.config import Config
        uri = Config.DATABASE_URI
    vips_operators = load_vips_operators(args.input)
    print(f'VIPS operators: {len(vips_operators)}')

    engine = sa.create_engine(uri)
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            report = sync(conn, vips_operators, create_missing=not args.no_create,
                          refresh_local=not args.keep_local_data)
            if args.csv:
                write_csv(args.csv, ILO_CSV_COLUMNS, report['csv_rows'])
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
