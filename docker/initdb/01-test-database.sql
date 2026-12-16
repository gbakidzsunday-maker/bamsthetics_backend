-- Runs once, when the Postgres container is first created.
-- The API uses bams_dev; the test suite uses bams_test so it never touches development data.
CREATE DATABASE bams_test OWNER bams;
