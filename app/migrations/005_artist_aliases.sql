-- Other spellings of an artist, such as the Hebrew and English forms of one name. New plays
-- that arrive under such a name go to the artist it points to.
CREATE TABLE artist_aliases (
    name_key  text PRIMARY KEY,
    artist_id bigint NOT NULL REFERENCES artists
);
CREATE INDEX ON artist_aliases (artist_id);
