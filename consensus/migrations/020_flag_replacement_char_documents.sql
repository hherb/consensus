-- Flag the documents stored before 017 whose text holds U+FFFD (issue #156;
-- repo owner's decision, 2026-12-27).
--
-- Before #78 a text document that was not valid UTF-8 was decoded with
-- errors="replace", which puts U+FFFD where a character was lost. 017 gave
-- every existing row fidelity 'full', so those read as a faithful parse.
-- A genuine document can hold U+FFFD too; it gets the same mild warning.
--
-- Only rows older than 017 and still 'full': a later row's parse was
-- recorded when it was stored, and a row 018 flagged keeps its own note.
-- char(65533) is U+FFFD.
UPDATE documents
   SET fidelity = 'degraded',
       parse_notes = '["The text holds replacement characters (U+FFFD), so some characters may have been lost when this document was stored. If passages look garbled, re-add the file saved as UTF-8."]'
 WHERE fidelity = 'full'
   AND instr(markdown, char(65533)) > 0
   AND created_at < (SELECT applied_at FROM migrations WHERE version = 17);
