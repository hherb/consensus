-- Stop retrieving passages from the pre-#78 scanned-PDF rows (issue #80,
-- option 2; repo owner's decision, 2026-12-27).
--
-- 018 flagged the documents whose stored text is the literal '(Empty PDF)',
-- but left their chunk in place, so doc_ask and the library search could
-- still retrieve that string as a passage. Deleting the chunks and their
-- embeddings leaves those two nothing to retrieve. The document row, its
-- text and its warning stay, so the user still sees that the file was added
-- and that it needs OCR.
--
-- The embeddings go first and by name: ON DELETE CASCADE only fires on a
-- connection that has switched foreign_keys on.
DELETE FROM document_chunk_embeddings
 WHERE chunk_id IN (
       SELECT c.id
         FROM document_chunks c
         JOIN documents d ON d.id = c.document_id
        WHERE d.markdown = '(Empty PDF)');

DELETE FROM document_chunks
 WHERE document_id IN (
       SELECT id FROM documents WHERE markdown = '(Empty PDF)');
