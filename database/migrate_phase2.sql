-- Phase 2 migration: add per-user API key columns to user_settings
-- Run this once against your Supabase Postgres database.

ALTER TABLE user_settings
  ADD COLUMN IF NOT EXISTS groq_api_key    TEXT,
  ADD COLUMN IF NOT EXISTS gemini_api_key  TEXT,
  ADD COLUMN IF NOT EXISTS ai_provider     VARCHAR DEFAULT 'groq',
  ADD COLUMN IF NOT EXISTS email_sender    VARCHAR,
  ADD COLUMN IF NOT EXISTS email_password  TEXT,
  ADD COLUMN IF NOT EXISTS smtp_host       VARCHAR DEFAULT 'smtp.gmail.com',
  ADD COLUMN IF NOT EXISTS smtp_port       INTEGER DEFAULT 587,
  ADD COLUMN IF NOT EXISTS hunter_api_key  TEXT,
  ADD COLUMN IF NOT EXISTS rapidapi_key    TEXT;
