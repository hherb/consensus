"""Tuning constants for the document RAG pipeline.

Kept in their own module so that every other module in the package can import
them without depending on the package ``__init__``.
"""

from ..models import ParseFidelity, SummaryStatus

# Chunking defaults
DEFAULT_CHUNK_SIZE = 500  # characters
DEFAULT_CHUNK_OVERLAP = 100  # characters

# RAG defaults
RAG_TOP_K = 5
MIN_SIMILARITY_THRESHOLD = 0.3

# Timeout for URL fetching
URL_FETCH_TIMEOUT = 30.0

# Timeout for interpretation LLM calls
LLM_TIMEOUT = 120.0

# Budget for one doc_add call: fetch, parse, summary call and storage. It is
# self-timed (tools.SELF_TIMED_TOOL_NAMES) because the summary alone may take
# LLM_TIMEOUT, far past the registry's generic tool timeout (#102).
DOC_ADD_DEADLINE = 180.0  # seconds

# Sampling temperature for interpretation LLM calls (summaries, RAG answers)
INTERPRETATION_TEMPERATURE = 0.3

# Max chars to send to LLM for summarization in a single call
SUMMARY_CHUNK_LIMIT = 4000

# Max chars of a document sent to the LLM when generating its summary
SUMMARY_EXCERPT_CHARS = 3000

# Max chunks considered when searching the whole document library
LIBRARY_SEARCH_LIMIT = 20

# Max chars of a document summary shown in a doc_list entry
SUMMARY_SNIPPET_CHARS = 150

# Max section headers listed when a doc_get_chapter header does not match
AVAILABLE_HEADERS_HINT = 10

# Max chars of each retrieved passage returned by doc_ask
PASSAGE_PREVIEW_CHARS = 500

# Summary generation outcome recorded in documents.summary_status. The
# values live on models.SummaryStatus so the db layer can validate against
# the same source; these aliases keep this package's call sites unchanged.
SUMMARY_STATUS_OK = SummaryStatus.OK.value
SUMMARY_STATUS_FAILED = SummaryStatus.FAILED.value
SUMMARY_STATUS_PENDING = SummaryStatus.PENDING.value

# Extraction fidelity reported by parse_document and stored in
# documents.fidelity; the values live on models.ParseFidelity.
FIDELITY_FULL = ParseFidelity.FULL.value
FIDELITY_DEGRADED = ParseFidelity.DEGRADED.value

# Above this share of U+FFFD replacement characters, a "text" document is
# really binary that was decoded with errors="replace" (issue #78 defect 7).
MAX_REPLACEMENT_CHAR_RATIO = 0.1

# Parse note for text that is not valid UTF-8 (issue #193); migration 020
# writes the same words on older rows.
LOSSY_DECODE_NOTE = (
    "The text holds replacement characters (U+FFFD), so some characters may "
    "have been lost when this document was stored. If passages look garbled, "
    "re-add the file saved as UTF-8."
)

# URL fetching retry policy (golden rule 5)
URL_FETCH_MAX_RETRIES = 3
URL_FETCH_BASE_DELAY = 1.0  # seconds, doubled per attempt

# Largest document accepted from a URL, in bytes. Checked against the
# content-length header and again while the body streams in, so a
# header-less (chunked) response is aborted mid-transfer instead of being
# read fully into memory first.
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024

# Minimum seconds between background embedding retries for a document whose
# last indexing pass failed. doc_ask re-kicks the pass so a transient
# embedder outage recovers by itself, and this interval is what stops every
# doc_ask call from hammering a service that is still down.
INDEXING_RETRY_INTERVAL = 60.0
