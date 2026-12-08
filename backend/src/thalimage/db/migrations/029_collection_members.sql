-- What a collection holds, in one place: a source preset holds its source's
-- images, any other collection its collection_images rows. Presets never
-- store collection_images rows (005_source_preset_constraint.sql), so the two
-- branches cannot both name the same collection.
--
-- One row per place: an image with several copies in a source appears once
-- per copy, so membership tests are unaffected but aggregates must count
-- DISTINCT content_hash.
CREATE VIEW collection_members (collection_id, content_hash) AS
    SELECT c.id, l.content_hash FROM collections c
        JOIN image_locations l ON l.source_id = c.source_id
        WHERE c.type = 'source_preset'
    UNION ALL
    SELECT ci.collection_id, ci.content_hash FROM collection_images ci;
