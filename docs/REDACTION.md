# Redaction policy

What the model, the audit log and later the traces may contain. Code: [`redaction.py`](../src/countersign/gateway/redaction.py), [`hooks.py`](../src/countersign/gateway/hooks.py).

Structured Stripe fields are handled by **selection**: only listed fields are copied, and none of them hold personal data. Redaction is for **free text**: the ticket body and order messages.

## What is replaced

| Data | Placeholder | How it is found |
|---|---|---|
| Email addresses | `[EMAIL_1]` | Pattern |
| Names | `[NAME_1]` | The customer's name from Stripe, whole or in part; otherwise cues such as "my name is", "Regards," and "Mr" |
| Street addresses, postcodes | `[ADDRESS_1]` | Address fields from Stripe; otherwise US and UK style patterns |
| Phone numbers | `[PHONE_1]` | Pattern, 10 to 15 digits |
| Last four card digits | `[LAST4_1]` | The card's digits from Stripe; otherwise cues such as "ending in" |
| Full card numbers | `[CARD_1]` | Pattern, 13 to 19 digits |
| US Social Security numbers | `[GOVID_1]` | Pattern |
| API keys | `[SECRET]` | Pattern shared with the audit log and repository scan |

- The same value gets the same placeholder for the whole ticket, so the model can still tell people and addresses apart.
- Text is normalised first, so full-width letters and zero-width characters can't hide a value.
- Text that imitates a placeholder is rewritten, so a customer can't forge one.

## What is withheld

| Data | Shown instead |
|---|---|
| Stripe metadata and descriptions | Nothing. They are still scanned for injection |
| Tracking numbers | Whether there is one |
| Decline codes `stolen_card`, `lost_card`, `pickup_card`, `fraudulent`, `merchant_blacklist` | `generic_decline`, [as Stripe advises](https://docs.stripe.com/declines/codes) |

## What the audit log holds

Object IDs, amounts, decisions and error type names. Never ticket text, replies, tool results or the text that triggered an injection flag.

## Evidence drafts

A draft is for a human, so it contains the customer's messages and real values in place of placeholders. Keys stay masked in the model's argument. Drafts are in `var/drafts`, which git ignores.

## Known gaps

- Names with no cue that aren't in Stripe, such as "my wife Jane". Names in scripts without capital letters.
- City names, and street addresses outside the US and UK styles, unless Stripe has them.
- Phone numbers under 10 digits, and values written in words ("jane at example dot com").
- Card digits mentioned with no cue before any charge has been read.
- It also over-redacts: a customer named "Example" hides that word everywhere. We accept that.

Pattern matching can't be complete. Use synthetic data only.
