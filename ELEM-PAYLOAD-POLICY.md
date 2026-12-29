# ELEM Payload Policy — Launcher

What may and may not travel in gadget payloads and logs. This is the
launcher's copy of the cross-gadget policy (Spec C1); the standby
gadget carries its own copy.

## Never in payloads or logs

- Medical or health details of any person
- Children's names, details, or identifying information
- Custody schedules or family-court details
- Credentials: passwords, tokens (SDK token, device tokens), API keys,
  PINs, verification codes
- Precise home address (places are referenced by label in logs;
  addresses exist only in the on-device places store)
- Employer-confidential information

## Allowed

- Command names, machine reason codes, and the G5 envelope fields
- Place labels (never addresses)
- Package names of apps elem asked to open
- Session state transitions (connected / reconnecting / offline)
- Sanitized crash metadata per Spec section 0.5 (fixed field
  allowlist; messages are type-and-code only, never free text)

## Enforcement in this codebase

- `SafeLogger` accepts only enum event names plus safe machine fields
  validated against `[A-Za-z0-9_.-]{1,64}` — there is no API that logs
  a raw payload.
- The Python overlay routes SDK logging through a redaction filter
  that replaces token values before emission; SDK debug logging stays
  off.
- The last-command card persists only safe fields (command, status,
  reason, locked flag, timestamp, command ID) — never params.
