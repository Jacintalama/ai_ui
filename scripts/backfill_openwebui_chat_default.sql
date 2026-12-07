-- Open WebUI v0.12 keeps a persisted JSON null ahead of DEFAULT_MODELS.
-- Installations that have not created config yet will seed it from Compose.
DO $$
BEGIN
    IF to_regclass('config') IS NOT NULL THEN
        UPDATE config
        SET value = to_json('auto_router.auto'::text),
            updated_at = EXTRACT(EPOCH FROM CURRENT_TIMESTAMP)::bigint
        WHERE key = 'ui.default_models'
          AND COALESCE(value #>> '{}', '') = '';
    END IF;
END;
$$;
