# Alianzas technical test: dataset

Everything in this folder is synthetic. The people, companies, phone numbers, products and prices are invented.

## Files

| File | Rows | What it is |
| --- | --- | --- |
| `alliances.csv` | 12 | Companies with an alliance, their code, owner and QR references |
| `executives.csv` | 8 | The Partnerships executives who own alliances |
| `business_numbers.csv` | 3 | The company WhatsApp numbers, one per market |
| `existing_leads.csv` | 30 | Leads already in the CRM before the events start |
| `webhook_events.jsonl` | 147 | Simulated inbound WhatsApp messages, in the order they were received |
| `conversations_eval.jsonl` | 12 | Finished conversations with expected extraction labels |

## alliances.csv

- `alliance_id`, `company_name`
- `code`: what employees type or what the QR pre-fills in the first message
- `country`, `language`, `market`: `market` is one of `MX`, `BR`, `LATAM`
- `owner_exec_id`: the executive who owns the alliance today
- `status`: `active`, `paused` or `ended`
- `qr_webinar_ref`, `qr_diffusion_ref`: the reference carried by each of the alliance's two QR codes

## executives.csv

- `exec_id`, `name`, `market`
- `active`: `false` when the person has left the company (`left_on` has the date)
- `max_concurrent_chats`: how many open conversations the person can hold at once

## existing_leads.csv

- `lead_id`, `full_name`, `phone`, `email`
- `alliance_id`, `owner_exec_id`: as recorded when the lead was last touched
- `status`: `new`, `contacted`, `converted` or `student`
- `created_on`, `last_inbound_at`

Phone numbers are stored the way people typed them, as in a real CRM.

## webhook_events.jsonl

One JSON object per line.

| Field | Meaning |
| --- | --- |
| `event_id` | Our ID for this delivery |
| `wa_message_id` | WhatsApp's ID for the message |
| `received_at` | When our endpoint received it (UTC). The file is sorted by this field |
| `sent_at` | When the person sent it (UTC) |
| `from_wa_id` | The sender's WhatsApp ID: digits only, with country code |
| `to_number` | The company number the person wrote to |
| `profile_name` | The sender's WhatsApp display name, when present |
| `type` | `text`, `audio` or `image` |
| `text` | The message text. Empty for non-text messages |
| `referral_ref` | The QR reference, when the conversation was opened from a QR code. Otherwise `null` |

Treat the file as a webhook you do not control. Replay it through your intake.

## conversations_eval.jsonl

One conversation per line, with `turns` (`role` is `lead`, `ai_agent` or `executive`) and an `expected` object.

| Field | Allowed values |
| --- | --- |
| `customer_profile` | `working_professional`, `manager`, `student`, `parent_buying_for_family`, `job_seeker` |
| `motivation` | `career_growth`, `travel`, `relocation`, `studies`, `personal_development`, `required_by_employer` |
| `product_offered` | `group_6m`, `group_12m`, `private_12m`, `junior_12m`, `none` |
| `price_offered` | `{amount, currency, period}` or `null`. `currency` is ISO 4217. `period` is `monthly` or `total`. It is the final price the executive offered |
| `purchased` | `true` or `false` |
| `reason_not_purchased` | `price`, `timing`, `needs_to_consult`, `not_interested`, `no_response`, `payment_issue`, or `null` when purchased |

Product names in the conversations map to the labels like this:

| Label | Spanish | Portuguese |
| --- | --- | --- |
| `group_6m` | Plan Grupal 6 meses | Plano Grupal 6 meses |
| `group_12m` | Plan Grupal 12 meses | Plano Grupal 12 meses |
| `private_12m` | Plan Privado 12 meses | Plano Privado 12 meses |
| `junior_12m` | Plan Junior 12 meses | Plano Junior 12 meses |

We will run your extraction on a second set of conversations in the live review.
