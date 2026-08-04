CREATE TABLE venues (

    venue_id        SERIAL PRIMARY KEY,

    venue_name      VARCHAR(150) NOT NULL,

    city            VARCHAR(100),

    country         VARCHAR(100),

    latitude        DECIMAL(9,6),

    longitude       DECIMAL(9,6)
);