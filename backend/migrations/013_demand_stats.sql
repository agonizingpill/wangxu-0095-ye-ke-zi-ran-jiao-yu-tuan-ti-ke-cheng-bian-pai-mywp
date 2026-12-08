CREATE TABLE wild_stat_reports (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    season text NOT NULL CHECK (season ~ '^[0-9]{4}-Q[1-4]$'),
    day_from date NOT NULL,
    day_to date NOT NULL CHECK (day_to >= day_from),
    state text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','published','superseded')),
    version smallint NOT NULL CHECK (version > 0),
    cohorts_total integer NOT NULL DEFAULT 0,
    requested_sessions integer NOT NULL DEFAULT 0,
    scheduled_sessions integer NOT NULL DEFAULT 0,
    fulfillment numeric(6,4),
    recommendations jsonb NOT NULL DEFAULT '[]'::jsonb,
    computed_by bigint REFERENCES users(id),
    computed_at timestamptz NOT NULL DEFAULT now(),
    published_by bigint REFERENCES users(id),
    published_at timestamptz,
    UNIQUE (season, version),
    CHECK ((state = 'draft') = (published_at IS NULL))
);
CREATE UNIQUE INDEX wild_stat_one_draft ON wild_stat_reports(season) WHERE state='draft';
CREATE UNIQUE INDEX wild_stat_one_published ON wild_stat_reports(season) WHERE state='published';

CREATE TABLE wild_stat_cohorts (
    report_id bigint NOT NULL REFERENCES wild_stat_reports(id),
    cohort_code text NOT NULL,
    school text NOT NULL,
    session_day date NOT NULL,
    party_size smallint NOT NULL,
    requested_sessions smallint NOT NULL CHECK (requested_sessions > 0),
    scheduled_sessions smallint NOT NULL CHECK (scheduled_sessions >= 0),
    shortfall smallint NOT NULL CHECK (shortfall >= 0),
    interest_tags text[] NOT NULL,
    unmet_interests text[] NOT NULL,
    interest_shortfalls jsonb NOT NULL,
    PRIMARY KEY (report_id, cohort_code)
);

CREATE TABLE wild_stat_interests (
    report_id bigint NOT NULL REFERENCES wild_stat_reports(id),
    interest text NOT NULL CHECK (interest IN ('water','plants','animals','fieldwork')),
    groups_total integer NOT NULL CHECK (groups_total >= 0),
    requested_sessions integer NOT NULL CHECK (requested_sessions >= 0),
    scheduled_sessions integer NOT NULL CHECK (scheduled_sessions >= 0),
    gap_sessions integer NOT NULL CHECK (gap_sessions >= 0),
    PRIMARY KEY (report_id, interest)
);

CREATE FUNCTION wild_stat_row_lock() RETURNS trigger AS $$
DECLARE
    parent_state text;
    parent_id bigint;
BEGIN
    parent_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.report_id ELSE NEW.report_id END;
    SELECT state INTO parent_state FROM wild_stat_reports WHERE id = parent_id;
    IF FOUND AND parent_state <> 'draft' THEN
        RAISE EXCEPTION '已发布的统计不可修改';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER wild_stat_cohorts_lock BEFORE INSERT OR UPDATE OR DELETE ON wild_stat_cohorts
    FOR EACH ROW EXECUTE FUNCTION wild_stat_row_lock();
CREATE TRIGGER wild_stat_interests_lock BEFORE INSERT OR UPDATE OR DELETE ON wild_stat_interests
    FOR EACH ROW EXECUTE FUNCTION wild_stat_row_lock();

CREATE FUNCTION wild_stat_report_lock() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.state <> 'draft' THEN
            RAISE EXCEPTION '已发布的统计不可删除';
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.state = 'draft' THEN
        IF NEW.state NOT IN ('draft','published') THEN
            RAISE EXCEPTION '统计草稿只能计算或发布';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT (OLD.state = 'published' AND NEW.state = 'superseded') THEN
        RAISE EXCEPTION '已发布的统计不可修改';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.season IS DISTINCT FROM OLD.season
        OR NEW.day_from IS DISTINCT FROM OLD.day_from
        OR NEW.day_to IS DISTINCT FROM OLD.day_to
        OR NEW.version IS DISTINCT FROM OLD.version
        OR NEW.cohorts_total IS DISTINCT FROM OLD.cohorts_total
        OR NEW.requested_sessions IS DISTINCT FROM OLD.requested_sessions
        OR NEW.scheduled_sessions IS DISTINCT FROM OLD.scheduled_sessions
        OR NEW.fulfillment IS DISTINCT FROM OLD.fulfillment
        OR NEW.recommendations IS DISTINCT FROM OLD.recommendations
        OR NEW.computed_by IS DISTINCT FROM OLD.computed_by
        OR NEW.computed_at IS DISTINCT FROM OLD.computed_at
        OR NEW.published_by IS DISTINCT FROM OLD.published_by
        OR NEW.published_at IS DISTINCT FROM OLD.published_at THEN
        RAISE EXCEPTION '已发布的统计数字不可修改';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER wild_stat_reports_lock BEFORE UPDATE OR DELETE ON wild_stat_reports
    FOR EACH ROW EXECUTE FUNCTION wild_stat_report_lock();
