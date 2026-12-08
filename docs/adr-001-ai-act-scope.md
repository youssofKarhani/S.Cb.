# ADR 001: How the EU AI Act and GDPR shape S.Cb.

**Status:** accepted · **Date:** 2026-12 · *Engineering reasoning, not legal advice.*

## Context
S.Cb. infers emotions from the text a person sends to an LLM. The EU AI Act treats emotion recognition specially:

- **Art. 3(39)** defines an *emotion recognition system* as one that infers emotions or intentions "on the basis of their **biometric data**".
- **Art. 5(1)(f)** prohibits using emotion recognition systems in the **workplace and in education** (with medical and safety exceptions).
- **Art. 50(3)** requires deployers of emotion recognition systems to **inform the people exposed** to them.

S.Cb. reads **typed text only**, with no face, voice, physiological or other biometric signals. On a plain reading of Art. 3(39), it is therefore most likely *not* an "emotion recognition system" in the Act's sense, and Art. 5(1)(f) and Art. 50(3) would not apply. This is our interpretation. The Commission's guidelines and national regulators may read the scope differently, and member states can be stricter.

Separately, inferred emotions about an identifiable person are **personal data** under the GDPR, whatever the AI Act says.

## Decision
Design as if the strictest reading applied, because doing so costs almost nothing:

1. **Self-use only, by architecture.** Emotion results go back only to the caller who sent the message. There is no admin view, no cross-user query, no export, and no dashboard of other people's moods. The wrapper must not be deployed to monitor employees or students. If it were, it would very likely fall under Art. 5(1)(f) (for example, if voice were ever added) and would be ethically wrong in any case.
2. **Transparency by default.** Every response states what was inferred (`X-SCb-Analysis-Result`) and whether it changed the model's behaviour (`X-SCb-Adapted`). The demo page shows this to the user and says so up front.
3. **Opt-out per request.** `X-SCb-Analysis: off` makes the wrapper a plain proxy; `X-SCb-Adapt: off` keeps the analysis but never alters the prompt.
4. **Data minimisation.**
   - Message content is never stored or logged.
   - The rolling mood (the last 4 score vectors) lives only in RAM, is keyed by a caller-chosen session id, expires after 30 minutes idle, and can be deleted immediately (`DELETE /v1/sessions/{id}`).
   - Logs and metrics hold labels and counts only.
5. **Local inference, then redaction.** The emotion model runs inside the wrapper, so the analysis itself never leaves the deployment. Emails, phone numbers, IBANs, card numbers and API keys are redacted before the prompt reaches the provider.
6. **Non-diagnostic framing.** Outputs are described as text-mood signals, never as mental-health assessments.

## Consequences
- The product is a personal or developer tool, not a monitoring product. That limits commercial use cases on purpose.
- Without persistent storage there is no long-term mood history. Any future history feature would need explicit consent, retention limits and an erasure path designed in from the start.
- Regex redaction misses names, addresses and free-text personal details. This is documented as a known limitation.
