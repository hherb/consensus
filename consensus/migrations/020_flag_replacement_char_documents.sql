-- Flag the documents stored before 017 whose text holds U+FFFD (issue #156;
-- repo owner's decision, 2026-12-27).
--
-- Text that is not valid UTF-8 is decoded with errors="replace", which puts
-- U+FFFD where a character was lost (since #78 a text that is more than 10%
-- U+FFFD is refused). 017 gave every existing row fidelity 'full', so those
-- read as a faithful parse. A genuine document can hold U+FFFD too; it gets
-- the same mild warning.
--
-- Only rows older than 017 and still 'full': their fidelity was never
-- recorded, and a row 018 flagged keeps its own note. A row stored since is
-- left alone, though a lossy decode is still stored as 'full' (issue #193).
-- char(65533) is U+FFFD.
UPDATE documents
   SET fidelity = 'degraded',
       parse_notes = '["The text holds replacement characters (U+FFFD), so some characters may have been lost when this document was stored. If passages look garbled, re-add the file saved as UTF-8."]'
 WHERE fidelity = 'full'
   AND instr(markdown, char(65533)) > 0
   AND created_at < (SELECT applied_at FROM migrations WHERE version = 17);
