"""Under Scope: media and claim verification (integration phase 05).

Ported from strata-scraper's services/verify/. Three questions, answered by
separate modules that the two job runners in `jobs.py` stitch together:

- Is this image/video AI-generated or manipulated?  -> `forensics.py`
  (metadata, C2PA - always local) + `detectors.py` (an external detector API)
- Where did it first appear?                         -> `reverse_search.py`
  + `provenance.py` (external)
- Is this claim true?                                -> `claims.py` (the
  configured LLM) + `evidence.py` (the local corpus the requester can see,
  plus external fact-check/news/web search)

`verdict.py` turns the signals into a verdict with a rule table - the LLM
never decides a media verdict, and for claims it may only judge evidence we
actually hold, with quotes that are checked against that text.

Offline by default (`providers.py`): every external provider needs the
VERIFY_EXTERNAL_PROVIDERS_ENABLED master switch, its own setting, and the
requester's explicit `use_external_providers` on that check; what was sent
to whom is recorded on the request (`external_calls`). The verdict is the
tool's, stored on `verification_requests` - never written into the analyst's
evidence assessment (evidence_provenance_reviews).
"""
