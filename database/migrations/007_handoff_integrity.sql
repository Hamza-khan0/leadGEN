BEGIN IMMEDIATE;

-- Ready receipts created before validation must be backed by durable module records.
UPDATE planner_handoffs AS handoff
SET status = 'pending', reference = NULL, error_code = NULL,
    updated_at = CAST(strftime('%s', 'now') AS REAL)
WHERE handoff.status = 'ready' AND (
    (handoff.consumer = 'scheduler' AND NOT EXISTS (
        SELECT 1 FROM campaign_schedules AS schedule
        JOIN campaign_plans AS plan ON plan.campaign_id = schedule.campaign_id
        WHERE schedule.campaign_id = handoff.campaign_id
          AND schedule.plan_version = json_extract(plan.plan_json, '$.plan_version')
          AND handoff.reference = 'schedule:' || schedule.campaign_id || ':' || schedule.plan_version
    )) OR
    (handoff.consumer = 'coding' AND NOT EXISTS (
        SELECT 1 FROM scraper_artifacts AS artifact
        JOIN coding_jobs AS job ON job.campaign_id = artifact.campaign_id
        JOIN campaign_plans AS plan ON plan.campaign_id = artifact.campaign_id
        WHERE artifact.campaign_id = handoff.campaign_id AND artifact.reference = handoff.reference
          AND artifact.plan_version = json_extract(plan.plan_json, '$.plan_version')
          AND job.plan_version = artifact.plan_version AND job.status = 'ready'
    ))
);

UPDATE campaign_schedules AS schedule
SET status = 'staged', activated_at = NULL, next_run_at = NULL,
    updated_at = CAST(strftime('%s', 'now') AS REAL)
WHERE schedule.status = 'active' AND EXISTS (
    SELECT 1 FROM planner_handoffs AS handoff
    WHERE handoff.campaign_id = schedule.campaign_id AND handoff.status != 'ready'
);

UPDATE scraper_runs AS run
SET status = 'skipped', claim_token = NULL, lease_until = NULL,
    error_code = 'scraper_artifact_unavailable', result_json = NULL,
    updated_at = CAST(strftime('%s', 'now') AS REAL)
WHERE run.status = 'queued' AND NOT EXISTS (
    SELECT 1 FROM scraper_artifacts AS artifact
    JOIN coding_jobs AS job ON job.campaign_id = artifact.campaign_id
    JOIN planner_handoffs AS handoff ON handoff.campaign_id = artifact.campaign_id
           AND handoff.consumer = 'coding' AND handoff.status = 'ready'
           AND handoff.reference = artifact.reference
    WHERE artifact.reference = run.scraper_reference AND artifact.campaign_id = run.campaign_id
      AND artifact.plan_version = run.plan_version
      AND job.plan_version = artifact.plan_version AND job.status = 'ready'
);

COMMIT;
