# VIPS VI and IRP integration field mappings

## Scope and sources

This document compares the VIPS create-impoundment and create-prohibition request
schemas with the digital forms models and the supplied VIPS code-table response.
The form handler sends VI and IRP data to the VIPS API using these mappings.
The OpenAPI document, code-table response, and repository migration seeds are
snapshots; they do not establish the contents of the current database or a live
VIPS environment.

- VIPS OpenAPI document v1.4 (`vips-api-docs1.4.json`, provided separately)
- Supplied code-table response (provided separately)
- [VIForm](../python/common/models/vi_form.py)
- [IRPForm](../python/common/models/irp_form.py)
- [Event](../python/common/models/event.py)
- [Form-handler data loader](../python/form_handler/actions.py#L59)

## Code-table and cross-reference recommendations

| VIPS code table | Source | Recommendation |
| --- | --- | --- |
| `policeDetachments` | [agency](../python/common/models/agency.py), [agency_cross_refs](../python/common/models/agency_crossref.py) | The cross-reference table already has a mapping for agency ID to VIPS `vips_policedetachments_agency_id`. Refresh it with [sync_agency_cross_ref.py](../python/scripts/sync_agency_cross_ref.py); see [Synchronizing agencies](#synchronizing-agencies). |
| `impoundLotOperators` | [impound_lot_operator](../python/common/models/impound_lot_operator.py), [ilo_cross_ref](../python/common/models/ilo_id_crossref.py) | The cross-reference uses the local operator ID and includes fields for all VIPS operator details. The migration discards old mappings; the [sync script](../python/scripts/sync_ilo_cross_ref.py) populates it from VIPS. |
| `jurisdictions` | [jurisdiction_cross_ref](../python/common/models/jurisdiction_crossref.py) | Reuse for driver and plate jurisdictions. Migration `5b1d0e7a9c42` corrects the VIPS codes for Newfoundland (`NF`), Nebraska (`NE`), Tennessee (`TN`) and U.S. Minor Outlying Islands (`FD`). |
| `provinces` | [province](../python/common/models/province.py), [province_cross_ref](../python/common/models/province_crossref.py) | The cross-reference maps local province codes to VIPS province and country codes. Five US territories and `ZZ` have no confirmed VIPS province code and remain unmapped. |
| `countries` | [province_cross_ref](../python/common/models/province_crossref.py) | The cross-reference stores VIPS country codes `CAN`, `USA`, or `OTH`; `ZZ` maps to `OTH`. The intended fallback for a code not in the table is `OTH`; lookup logic has not yet been implemented. |
| `originalCauses` / `IMP` | [impound_reason_codes](../python/common/models/impound_reason_codes.py) | Reuse for VI causes and validate against the active IMP group. All 11 seeded mappings appear in this snapshot. |
| `originalCauses` / `IRP` | [irp_prohibition_type](../python/common/models/irp_prohibition_type.py), [irp_cause_cross_ref](../python/common/models/irp_cause_crossref.py) | The cross-reference stores the proposed IRP mappings below, subject to confirmation with VIPS. Do not reuse the IMP codes for prohibitions. |
| `vehicleTypes` | [vehicle_type](../python/common/models/vehicle_type.py) | The values DF uses match the VIPS codes. |
| `registrationRoles` | Registration context | `REGOWN` = registered owner; `DRVR` = driver; `LESE` = lessee. Use context and validate against active codes; no local table required. |
| `addresses` | Registration context | `RES`, `MAIL`, `BUSI`. Select according to address meaning; no local table required. |
| `noticeTypes`, `noticePrefixNos` | VI and IRP form numbers | Validate `IMP` and `IRP` prefixes against their respective active groups. No local cross-reference needed; preserve prefixes and leading zeroes. |
| `dreEvaluations` | No IRP source identified | This will not be used. No mapping needed for the current IRP data. |

### Reconciliation findings

Comparing migration seeds with the supplied response found 43 of 171 seeded
agency mappings and 21 of 187 seeded lot mappings whose VIPS IDs are absent from
this snapshot. Three of 302 seeded jurisdiction mappings also target codes
absent from the supplied jurisdiction list. These comparisons do not establish
current database state or why values are absent.

The supplied jurisdiction and province groups are not interchangeable. For
example, `CF`, `NE`, `NF`, `NR`, `PR`, `TN`, and `XX` appear only in
jurisdictions, while `NA`, `NL`, `TS`, `UP`, and `VI` appear only in provinces.

### Proposed IRP cause translation

These mappings use the [local IRP type seed](../python/prohibition_web_svc/migrations/versions/691dbc1c9a0b_add_irp_models.py#L80)
and supplied `originalCauses.IRP` descriptions.

| Local `irp_prohibition_type` | VIPS `originalCauseCd` |
| --- | --- |
| `BACWARN3` | `IRP3` |
| `BACWARN7` | `IRP7` |
| `BACWARN30` | `IRP30` |
| `BACFAIL` | `IRP90FAIL` |
| `BACREFUSAL` | `IRP90REFUS` |

The remaining supplied tables, including contact methods, data sources,
document/review/disposal tables, licence offices, release reasons and scheduling
tables, have no direct field in these two create requests. They need no
cross-reference for this scope.

### Synchronizing impound lot operators

After migration `07c4716c9b42`, run
[sync_ilo_cross_ref.py](../python/scripts/sync_ilo_cross_ref.py) to update
`impound_lot_operator` and `ilo_cross_ref` from VIPS:

```
python -m python.scripts.sync_ilo_cross_ref                    # dry run, fetches /codetables
python -m python.scripts.sync_ilo_cross_ref --csv ilo.csv      # also write the proposed mapping to a CSV
python -m python.scripts.sync_ilo_cross_ref --apply            # commit
python -m python.scripts.sync_ilo_cross_ref --input codetables.json --apply
```

Without `--input` it calls `/codetables` using OAuth2 client credentials from
`VIPS_API_ROOT_URL`, `VIPS_TOKEN_URL`, `VIPS_CLIENT_ID` and `VIPS_CLIENT_SECRET`;
the database comes from `--database-uri` or the form handler `Config`.
`--csv PATH` writes every proposed pairing with a `status` (`new mapping`,
`new operator`, `updated`, `ambiguous`, `no match`, `stale`) and a `note`, even in a dry run. It is a
dry run (report only, rolled back) unless `--apply` is given.

Matching:

- Existing cross-references are kept and refreshed with the latest VIPS data.
- Otherwise a local operator is paired with a VIPS operator by name, ignoring
  case, punctuation, "(...)" qualifiers and generic words (Ltd, Inc, Auto, &,
  Services...), so `ARROWSMITH TOWING` matches `Arrowsmith Auto & Towing`.
  Business and legal names are both compared.
- A near match needs confirmation from the phone/fax number or the street
  number and name; an exact core-name match is accepted alone, and a close match
  is also accepted when the city is the same.
- Pairing is one-to-one, best score first. Candidates with a near-equal competitor
  are reported as ambiguous and left alone for manual review.
- VIPS operators with no match create new local operators.

Matched and created operators take their name, print name, address, city and
first phone number from VIPS; empty VIPS values never blank local data
(`--keep-local-data` skips this refresh). `ilo_cross_ref` keeps all VIPS fields,
including all phone and fax numbers. Every text column of
`impound_lot_operator` is converted to upper case. Use `--no-create` to avoid
creating local rows. The web service caches the operator list, so changes may
take up to the configured cache timeout to appear.

### Synchronizing agencies

Run [sync_agency_cross_ref.py](../python/scripts/sync_agency_cross_ref.py) to
update `vips_policedetachments_agency_id` and `vips_policedetachments_agency_nm`
in `agency_cross_refs` from the VIPS police detachments:

```
python -m python.scripts.sync_agency_cross_ref                    # dry run, fetches /codetables
python -m python.scripts.sync_agency_cross_ref --csv agency.csv   # also write the proposed mapping to a CSV
python -m python.scripts.sync_agency_cross_ref --apply            # commit
python -m python.scripts.sync_agency_cross_ref --input codetables.json --apply
```

API access and database selection are the same as for the operator script
(`--input`, the `VIPS_*` environment variables, `--database-uri`). It is a dry
run (report only, rolled back) unless `--apply` is given. `--csv PATH` writes
every proposed pairing, even in a dry run, with `status`, `note`, `agency_id`,
`agency_name`, `agency_city`, the current stored VIPS id and name, and the
proposed `vips_id` and `vips_name`. Statuses are `unchanged`, `updated`, `new`,
`review`, `ambiguous`, `no match` and `Only in VIPS`. The final log section and
CSV rows list VIPS detachments not matched, suggested, or currently linked to
any agency; those rows leave the agency fields empty.

Matching:

- A stored id that exists in VIPS and still describes the same detachment (same
  stored name, or a name matching the agency) is kept and gets the current VIPS
  name.
- BCHP agencies map to the provincial `(P)` detachment and RCMP agencies to the
  municipal `(M)` one when a name has both, e.g. `BCHP Squamish` ->
  `Squamish (P)` and `RCMP Squamish` -> `Squamish (M)`. This also corrects an
  existing id that points at the other one.
- Rows with no id, an id VIPS no longer has, or an id that now names a different
  detachment are matched by name: the stored VIPS name, agency name, ICBC
  detachment name and city are compared, ignoring generic words such as RCMP,
  Police, Dept and BCHP. Only confident, unambiguous matches are written.
- When candidates are otherwise ambiguous, a clearly closer full agency name
  can break the tie (for example `BCHP BURNABY` prefers `BCHP - Burnaby` over
  `Burnaby`). The `(M)`/`(P)` preference above takes precedence.
- If an ambiguity remains and exactly one candidate is not linked to another
  agency, it is selected after other matches have been processed. Competing
  ambiguous agencies are left for review rather than arbitrarily claiming it.
- Several equally good candidates (for example `Surrey (M)` vs `Surrey (P)` for a
  municipal police agency, or an ICBC detachment name that points to a
  neighbouring detachment) are reported as `ambiguous` and left unchanged for
  manual review; rows with no candidate are `no match`.
- A row with a deliberate mapping whose stored VIPS name no longer exists in VIPS
  (e.g. a BCHP row mapped to a traffic services unit) is only given a suggestion
  (`review`). `--guess-known` applies these suggestions.

VIPS ids can differ between environments, so many stored ids may be reported as
stale when the script runs against a different VIPS environment than the one the
seed came from. Run it against the environment you target and check the CSV
before using `--apply`. Only the two VIPS columns of `agency_cross_refs` are
changed.

## VI: `POST /impoundments`

Required fields appear first. See the shared registration table for every
nested registration, address and licence field. Model values can be nullable,
so a candidate source does not guarantee a valid value for every submission.

| VIPS field | Requirement | Candidate source or rule |
| --- | --- | --- |
| `impoundment` | Required object | Populate fields below. |
| `registrations` | Required array | 1-10 registrations; driver and/or registered owner. |
| `vehicle` | Required object | Populate fields below. |
| `impoundment.impoundmentDt` | Required | `VIForm.date_of_impound`, `YYYY-MM-DD`. |
| `impoundment.impoundmentNoticeNo` | Required | `VIForm.VI_number` |
| `impoundment.originalCauseCds` | Required, at least one | VI reason flags and `irp_impound_duration` to `impound_reason_codes` to active IMP codes. In most of the cases the reason is in the flags like `excessive_speed	prohibited	suspended	street_racing` this will require logic to be added to the code.  |
| `impoundment.policeDetachmentId` | Required | Agency to `agency_cross_refs` to VIPS integer ID. |
| `impoundment.policeFileNo` | Required | `Event.agency_file_no`; nonblank, maximum 15 characters. |
| `vehicle.registrationNo` | Required | `Event.vehicle_registration_no`; nonblank, maximum 15 characters. May be missing. |
| `impoundment.judicialOrder` | Conditional | Required for FVPA causes; no clear source identified. When omitted or null, the API consults VIPS configuration.<br><br><b>I don't think we use will this.</b>  |
| `impoundment.dlJurisdictionCd` | Optional | `Event.driver_jurisdiction` to jurisdiction cross-reference;. |
| `impoundment.driverLicenceNo` | Optional | `Event.driver_licence_no`. |
| `impoundment.impoundLotOperatorId` | Optional | `Event.impound_lot_operator` to lot cross-reference. |
| `impoundment.policeOfficerNm` | Optional | User first/last name. |
| `impoundment.policeOfficerNo` | Optional | User badge number. |
| `impoundment.projectedReleaseDt` | Optional | No clear source or confirmed calculation.<br><br><b>I don't think we need this.</b>  |
| `impoundment.seizureLocationTxt` | Optional | `Event.intersection_or_address_of_offence` and `Event.offence_city` |
| `vehicle.commercialMotorCarrierId` | Optional | Candidate `Event.nsc_no`; confirm meaning. |
| `vehicle.licencePlateNo` | Optional | `Event.vehicle_plate_no`. |
| `vehicle.lpDecalValidYy` | Optional | Not used. |
| `vehicle.lpJurisdictionCd` | Optional | `Event.vehicle_jurisdiction` to jurisdiction cross-reference. |
| `vehicle.manufacturedYy` | Optional | `Event.vehicle_year`; validate and convert to integer. |
| `vehicle.nscJurisdictionTxt` | Optional | Candidate `Event.nsc_prov_state`; confirm expected representation. |
| `vehicle.vehicleColourTxt` | Optional | Resolve `Event.vehicle_colour` codes through `vehicle_colour.display_name` and join the names with commas. Missing optional mappings are logged and omitted. |
| `vehicle.vehicleIdentificationNo` | Optional | `Event.vehicle_vin_no`. |
| `vehicle.vehicleMakeTxt` | Optional | Look up `Event.vehicle_mk_md` in `vehicle` and take the part of `search` before ` - `; if no separator exists, use the whole value. |
| `vehicle.vehicleModelTxt` | Optional | Take the part of `vehicle.search` after the first ` - `, including when the make is empty. |
| `vehicle.vehicleStyleTxt` | Optional | `Event.vehicle_style`-> `vehicle_style` table. |
| `vehicle.vehicleTypeCd` | Optional | `Event.vehicle_type` |

## IRP: `POST /prohibitions`

Required fields appear first. See the shared registration table for every
nested registration, address and licence field.

| VIPS field | Requirement | Candidate source or rule |
| --- | --- | --- |
| `prohibition` | Required object | Populate fields below. |
| `registration` | Required object | Driver registration; see shared table below. |
| `prohibition.driverLicenceSeized` | Required | `IRPForm.driver_licence_seized`: explicitly validate `YES`/`NO` and convert to boolean. |
| `prohibition.noticeServedDt` | Required | `Event.confirmation_of_service_date`, converted from UTC to Pacific date. |
| `prohibition.noticeTypeCd` | Required | `IRP`. |
| `prohibition.originalCauseCd` | Required | `IRPForm.irp_prohibition_type` to IRP cause cross-reference. |
| `prohibition.policeDetachmentId` | Required | Agency to cross-reference to VIPS integer ID. |
| `prohibition.prohibitionNoticeNo` | Required | `IRPForm.irp_number`. |
| `prohibition.cityNm` | Optional | Resolve `Event.offence_city` to a city name. |
| `prohibition.dreEvaluationCds` | Optional | No source identified; supplied IRP code group is empty.<br>Not used. |
| `prohibition.expiryDt` | Optional | Not used. |
| `prohibition.incidentDtm` | Optional | Candidate `Event.date_of_driving` plus `time_of_driving`; requires confirmed timezone and RFC 3339 offset. |
| `prohibition.policeFileNo` | Optional | `Event.agency_file_no`. |
| `prohibition.policeOfficerNm` | Optional | User first/last name. |
| `prohibition.policeOfficerNo` | Optional | User badge number. |
| `prohibition.provinceCd` | Optional | Not used. |
| `prohibition.streetDetailsTxt` | Optional | `Event.intersection_or_address_of_offence`.  |
| `prohibition.tempDlEffectiveDt` | Optional | Not used. |
| `prohibition.tempDlExpiryDt` | Optional | Not used. |

## Shared registration, address and licence fields

These fields apply to each VI `registrations[]` item and the IRP `registration`.
Required and conditional fields appear first.

| Field relative to registration | Requirement | VI candidate | IRP candidate |
| --- | --- | --- | --- |
| `addresses` | Required array, 0-5 | Two entries if owner address, if available. | Driver address, if available. |
| `registrationRoleCd` | Required | `DRVR` \| `REGOWN`. | `DRVR`, subject to confirmation. |
| `addresses[].registrationAddressTypeCd` | Required when address supplied | `BUSI` for a confirmed business address; otherwise confirm `RES`. | Candidate `RES`; confirm address meaning. |
| One of `firstGivenNm`, `secondGivenNm`, `surnameNm`, `organizationNm` | At least one nonblank | Owner and driver first/last name or corporation name. | Driver given/last name. |
| `firstGivenNm` | Optional individually | `Event.driver_given_name`\| <br>`Event.regist_owner_first_name`. | `Event.driver_given_name`. |
| `secondGivenNm` | Optional individually | No distinct model field identified. | No distinct model field identified; do not assume how a combined given name should be split. |
| `thirdGivenNm` | Optional | No distinct model field identified. | No distinct model field identified; do not assume how a combined given name should be split. |
| `surnameNm` | Optional individually | `Event.driver_last_name` \| <br>`Event.regist_owner_last_name`. | `Event.driver_last_name`. |
| `organizationNm` | Optional individually | `Event.corporation_name` for a corporate owner; omit personal names. | No source identified. |
| `icbcEnterpriseId` | Optional | No model field identified. | No model field identified. |
| `licence` | Optional object | If driver, see fields below. | Driver licence fields below. |
| `addresses[].additionalDeliveryLineTxt` | Optional | No source identified. | No source identified. |
| `addresses[].addressFirstLineTxt` | Optional | `Event.driver_address` \| <br>`Event.regist_owner_address`. | `Event.driver_address`. |
| `addresses[].addressSecondLineTxt` | Optional | No distinct source identified. | No distinct source identified. |
| `addresses[].addressThirdLineTxt` | Optional | No distinct source identified. | No distinct source identified. |
| `addresses[].cityNm` | Optional | `Event.driver_city` \| <br>`Event.regist_owner_city`. | `Event.driver_city`. |
| `addresses[].countryNm` | Optional | Infer from the province. | Infer from the province. |
| `addresses[].postalCodeTxt` | Optional | `Event.driver_postal` \| <br>`Event.regist_owner_postal`. | `Event.driver_postal`. |
| `addresses[].provinceCd` | Optional | `Event.driver_prov` \| <br>`Event.regist_owner_prov` to province mapping. | `Event.driver_prov` to province mapping. |
| `licence.birthDt` | Optional | `Event.driver_dob`. | `Event.driver_dob`. |
| `licence.dlJurisdictionCd` | Optional | `Event.driver_jurisdiction` to jurisdiction mapping. | `Event.driver_jurisdiction` to jurisdiction mapping. |
| `licence.driverLicenceNo` | Optional | `Event.driver_licence_no`. | `Event.driver_licence_no`. |

## Integration considerations and open decisions

- Form notice numbers have nine numeric digits; the last is a check digit.
  Remove the check digit before sending the eight-digit notice number to VIPS.
  Preserve any leading zeroes.
- Both notice endpoints require JSON and OAuth2 client-credentials bearer
  authentication; successful creation returns `201`. Consult `GET /codetables`
  for active prefixes, causes, roles and detachment IDs.
- The [VIPS workflow](../python/form_handler/actions_vips.py) retains email in
  `send_to_vips_actions` and processes the `VIPS API` submission event with
  `send_to_vips_api_actions`. Existing
  submissions without that event are not sent retroactively.
- Configure `VIPS_API_ROOT_URL`, `VIPS_TOKEN_URL`, `VIPS_CLIENT_ID` and
  `VIPS_CLIENT_SECRET` for OAuth2 client credentials. Missing required data or
  cross-references fail the API event; missing optional mappings are logged and
  omitted from the request.
- After the notice is created, the handler uploads the stored PDF using OAuth2
  and multipart form data. VI uses `POST /impoundments/{noticeNo}/documents`
  with `documentTypeCd=MV2721`; IRP uses
  `POST /prohibitions/{noticeNo}/documents` with `documentTypeCd=MV2723`.
  The eight-digit notice number without its check digit is `noticeNo`. The file
  must be nonempty and no larger than 3 MiB. The event is marked sent only after
  the upload returns `201`;
  previously sent events are not backfilled.
- Notice, document-list and upload requests each send a separate UUID in
  `X-Correlation-ID` and log it as `request_id` in separate Splunk events. A successful notice
  response's `impoundmentId` for VI or `prohibitionId` for IRP, and a document
  response's `documentId`, are logged when present.
- Failed requests are retried; a `409` from notice creation is treated as
  success because the notice already exists. The handler then lists documents
  for that notice and skips the upload if a document with the expected type is
  already associated. A failed or invalid list response is retried without
  uploading. Otherwise a document upload must return `201`. A type match does
  not verify file contents, and concurrent uploads or writes not yet associated
  when the list is checked can still create duplicate documents.
- Notice and document failures record the error with its correlation ID and
  put the event on hold for retry. The hold action also records an event-on-hold
  error; for VI it changes the event status to `retrying` until the API succeeds.
- Payload mapping and document validation failures use error code `E11`;
  submission, upload, authentication and payload database failures use `E12`.
  Payload preparation failures are recorded and sent to the persistent failed
  queue; document validation and request failures retain the existing retry flow.
