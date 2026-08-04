CREATE TABLE seasons (
    season_id      SERIAL PRIMARY KEY,
    league_id      INT NOT NULL,

    season_name    VARCHAR(20) NOT NULL,

    start_date     DATE,
    end_date       DATE,

    CONSTRAINT fk_league
        FOREIGN KEY (league_id)
        REFERENCES leagues(league_id)
        ON DELETE CASCADE
);