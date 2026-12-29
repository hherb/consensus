# Chapter 9: Documents and Images

Consensus lets you attach reference materials to discussions so that both human and AI participants can work with real data, papers, and visuals.

## Documents

### Attaching Documents During Setup

In the **New Discussion** tab, the **Reference Documents** card lets you add documents:

- **+ Upload File** — Click to select a file from your computer (`.pdf`, `.html`, `.htm`, `.txt`, `.md`). In web mode a file may be up to 50 MB. Supported formats:
  - PDF (text extraction via pdfplumber; PyPDF2 is used as a fallback if it is installed)
  - HTML (text extraction via trafilatura)
  - Plain text / Markdown (should be UTF-8)
- **Add URL** — Paste a URL and click **Add URL**. Consensus fetches the page and extracts text content. Works with web pages, PDFs hosted online, and plain text files.

A toast confirms each addition (and appends any warning, see below). Each attached document is listed in the card with its title, size in characters and the start of its summary; the **✕** button removes it from the discussion.

**Tip:** add your participants before attaching documents. The document summary is written by the discussion's AI moderator (or, failing that, its first AI participant); with no AI entity in the discussion yet, the document is stored without a summary.

### What Gets Rejected

Some files cannot be turned into usable text, and Consensus refuses them with a message saying what to do rather than storing garbage:

- **Scanned or image-only PDFs** — there is no text to extract. Run OCR on the file first, then add the OCR'd version.
- **Text files with many characters that are not UTF-8** (more than about 10%) — re-save the file as UTF-8. With fewer, the file is kept and marked as a degraded extraction (see below).
- **Binary files** disguised as text or HTML, and pages with no readable text at all (e.g. pages that need JavaScript).
- **Private or internal addresses** — URLs whose host resolves to a private, loopback, link-local or otherwise non-public address (`localhost`, intranet hosts, cloud metadata endpoints) are refused, on every redirect, in every mode — including the desktop app. Consensus also connects only to the address it checked, so a host cannot switch to an internal address between the check and the download (when an HTTP proxy is configured in your environment or system settings, the proxy resolves the name instead).

URL fetches retry transient failures with backoff (honouring a server's `Retry-After` request up to 30 seconds), and a download is capped at 50 MB.

### Degraded Extractions and Failed Summaries

Not every problem is a rejection. If readability extraction fails on an HTML page — typically one behind a paywall or cookie wall — Consensus falls back to stripping the HTML tags. The text it keeps may contain navigation, cookie banners or script content rather than the article, so the document is marked as a **degraded extraction**, with the reason. Text that is not valid UTF-8 is marked the same way: the characters that could not be read were replaced.

This warning is never lost:

- The add toast says so, and the Documents card shows a **"Degraded extraction: …"** line under the document for as long as it is attached.
- AI participants see it too: `doc_list` prints it under the entry, `doc_ask` and `doc_summary` return it alongside their answer, and the text-reading tools prefix it to the text they return.

Similarly, if the summary could not be generated (for example because the provider was unavailable), the document is still stored, but the card shows **"The summary could not be generated."** and the AI tools say the summary is unavailable — a failed summary is never presented as if it were the document's summary.

### How Documents Are Processed

When you add a document, Consensus:

1. **Extracts text** from the source format
2. **Chunks** the text into ~500-character segments with 100-character overlap, respecting paragraph boundaries
3. **Stores** the text and chunks in the database, with a short LLM-generated summary
4. **Generates embeddings** for each chunk in the background (requires the embedding service configured in the **Memory** tab — see [Chapter 10](10_institutional_memory.md))

### What AI Participants Can Do with Documents

AI participants with document tools enabled (see [Chapter 8](08_tools_and_capabilities.md)) can:

- **Browse** — List documents, get section headers, read specific ranges or whole chapters (no embedding service needed)
- **Ask questions** — RAG-powered Q&A that retrieves the most relevant chunks and generates an answer with citations (requires embeddings). Only passages that are actually relevant are used; if nothing relevant is found, the tool says so instead of guessing. If the embedding service failed while indexing a document, `doc_ask` reports the service's error rather than claiming the document is "still indexing", and retries in the background once the service is back.
- **Summarise** — Map-reduce summarisation that works on documents of any length
- **Add new documents** — AI can add documents mid-discussion by URL or inline text. The same rejections and warnings apply, and one `doc_add` call may take at most 3 minutes; if it runs out of time, nothing is stored.

### Cross-Discussion Document Library

Documents persist in a shared library across discussions. AI participants can search the full library (not just documents attached to the current discussion) using `doc_list(full_library=true, query="...")`; this search uses embeddings.

## Images

### Attaching Images During Setup

In the **Reference Images** card:

- **+ Upload Image** — Select from your computer (max 20 MB per image)
- **Add URL** — Paste an image URL and click **Add URL** (same 20 MB cap; private and internal addresses are refused, as for documents)

**Supported formats:** PNG, JPEG, GIF, WebP, SVG

Raster images (PNG, JPEG, GIF, WebP) must be valid image files — a file that cannot be decoded as the image type it claims to be is rejected. Images larger than 2048 pixels in any dimension are automatically resized, keeping their format.

### How AI Participants See Images

This depends on the model's capabilities. Consensus decides whether a model accepts images from OpenRouter's model catalogue (see [Chapter 16](16_cost_tracking.md)), falling back to recognising well-known vision model names:

- **Vision-capable models** (GPT-4o, Claude 3 Opus/Sonnet/Haiku, Gemini Pro/Flash, etc.) — Images are sent directly as base64-encoded visual content in the model's context. These models can see and reason about the images natively.
- **Text-only models** — Can use the `describe_image` tool to get an LLM-generated text description of any attached image. The description is written by the calling participant's own model if it accepts images, otherwise by the moderator's model if that one does.

**SVG images** are stored, listed and shown in the UI, but never sent to a model: vision APIs do not accept SVG, so `describe_image` refuses them and models only see that the image exists.

### Image Storage

Images are stored on disk in the platform data directory under an `images/` subdirectory. Metadata is tracked in the database, including per-discussion and per-message image associations.
