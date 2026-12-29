# MV6020 to ODW payload mappings

The form handler sends original MV6020 submissions to ODW through RIDE:

- **Endpoint:** `POST ${RIDE_API_URL}/dfV2events/mv6020submitted`
- **Authentication:** `ride-api-key` header
- **Content type:** `application/json`

The request contains `typeofevent`, `mv6020Payload`, and, when coordinates are available, `locationRequestPayload`. The implementation is in [ride_actions.py](python/common/ride_actions.py); the database lookups are in [actions_mv6020.py](python/form_handler/actions_mv6020.py).

## Event fields

| Request field | Database source | Transformation or notes |
|---|---|---|
| `typeofevent` | Constant | `mv6020_submitted` |
| `mv6020Payload.eventID` | `submission.submission_id` | Submission ID, not the submission-event ID |
| `mv6020Payload.eventVersion` | Constant | `1.0` |
| `mv6020Payload.eventDtm` | `submission.created_dt` | Converted to Pacific time and formatted as `YYYY-MM-DD HH:MM:SS` |
| `mv6020Payload.eventType` | Constant | `mv6020_submitted` |
| `mv6020Payload.collisionCaseNumber` | `TAR.collision.collision_case_num` | Direct |
| `mv6020Payload.policeFileNumber` | `TAR.collision.police_file_num` | Direct |
| `mv6020Payload.dateOfCollision` | `TAR.collision.date_collision` | `YYYY-MM-DD` |
| `mv6020Payload.timeOfCollision` | `TAR.collision.time_collision` | `HH:MM`; `null` if unknown |
| `mv6020Payload.reportedDate` | `TAR.collision.date_reported` | `YYYY-MM-DD` |
| `mv6020Payload.icbcSubmissionDate` | `TAR.collision.icbc_submission_date` | Converted to Pacific time and formatted as `YYYY-MM-DD HH:MM:SS`; `null` if absent |
| `mv6020Payload.collisionType` | `TAR.additional_collision_details.collision_type` | `null` if the details record is absent |
| `mv6020Payload.vjurCde` | `agency.vjur` | Agency referenced by `TAR.collision.prime_file_vjur`; `null` if not found |
| `mv6020Payload.enforcementAgencyName` | `agency.agency_name` | Same agency lookup; `null` if not found |
| `mv6020Payload.icbcPoliceAgencyCode` | `TAR.collision.police_agency_code` | Direct |
| `mv6020Payload.badgeNumber` | `user.badge_number` | User referenced by `TAR.collision.completed_by_id`; `null` if not found |
| `mv6020Payload.officerDisplayName` | `user.display_name` | Same user lookup; `null` if not found |
| `mv6020Payload.cityName` | `TAR.location.city_name` | Direct |
| `mv6020Payload.streetOn` | `TAR.location.street_on` | Direct |
| `mv6020Payload.streetAt` | `TAR.location.street_at` | Direct |

The datetime conversion treats the stored value as UTC before converting it to `America/Vancouver`. Collision, location, and additional-details lookups use original revision `0`.

## Location fields

`locationRequestPayload` is included only when both stored latitude and longitude are non-null. The location record itself is required.

| Request field | Database source | Transformation or notes |
|---|---|---|
| `locationRequestPayload.latitude` | `TAR.location.lat_decim_degrees` | JSON number |
| `locationRequestPayload.longitude` | `TAR.location.long_decim_degrees` | JSON number |
| `locationRequestPayload.requestedAddress` | `TAR.location.street_on`, `street_at`, `city_name` | Constructed address, described below |
| `locationRequestPayload.fullAddress` | Same as `requestedAddress` | Same constructed string; not a geocoded address |

The address joins nonempty, trimmed street values with `/`, then appends the nonempty, trimmed city with `, `. For example: `Douglas Street/Fort Street, Victoria`. If both street fields are empty or whitespace, the address is `NA`, even when the city or highway fields are populated. `street_desc` is not included.
