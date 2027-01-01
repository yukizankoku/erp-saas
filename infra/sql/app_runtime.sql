\set ON_ERROR_STOP on
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_runtime') THEN
    CREATE ROLE app_runtime LOGIN;  -- default: NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION
  END IF;
END
$$;

-- Hentikan bila role (sudah ada / dibuat pihak lain) dapat melewati RLS atau mengelola role/database.
DO $$
DECLARE
  r record;
  privileged text[];
BEGIN
  SELECT oid, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication
    INTO STRICT r FROM pg_roles WHERE rolname = 'app_runtime';
  IF r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication THEN
    RAISE EXCEPTION 'app_runtime has unsafe attributes (super=%, bypassrls=%, createrole=%, createdb=%, replication=%)',
      r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolreplication;
  END IF;
  SELECT array_agg(g.rolname::text ORDER BY g.rolname) INTO privileged
    FROM pg_roles g
   WHERE g.oid <> r.oid AND pg_has_role(r.oid, g.oid, 'MEMBER')
     AND (g.rolsuper OR g.rolbypassrls OR g.rolcreaterole OR g.rolcreatedb OR g.rolreplication);
  IF privileged IS NOT NULL THEN
    RAISE EXCEPTION 'app_runtime is a member of privileged roles: %', privileged;
  END IF;
END
$$;
ALTER ROLE app_runtime LOGIN;

GRANT CONNECT ON DATABASE :"dbname" TO app_runtime;
-- PostgreSQL < 15 (dan database hasil upgrade darinya) memberi CREATE di schema public ke PUBLIC.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app_runtime;
REVOKE CREATE ON SCHEMA public FROM app_runtime;

-- Tabel & sequence yang sudah ada.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_runtime;
-- Tabel & sequence yang dibuat migrasi berikutnya oleh owner.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO app_runtime;

-- Aplikasi tidak boleh mengubah status migrasi, juga tabel global `tenants` (tanpa RLS; ditulis hanya oleh
-- kode platform dengan role owner — migrasi 0001). GRANT ... ON ALL TABLES di atas memberi ulang hak tulis,
-- jadi dicabut lagi di sini setiap kali skrip dijalankan.
DO $$
DECLARE
  part regclass;
BEGIN
  IF to_regclass('public.alembic_version') IS NOT NULL THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.alembic_version FROM app_runtime;
  END IF;
  IF to_regclass('public.tenants') IS NOT NULL THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.tenants FROM app_runtime;
  END IF;
  -- Paket tenant (migrasi 0018, ADR 0020): global tanpa RLS, SELECT saja; trial baru hanya lewat
  -- fungsi SECURITY DEFINER `platform_start_trial`.
  IF to_regclass('public.tenant_plans') IS NOT NULL THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.tenant_plans FROM app_runtime;
  END IF;
  -- Migrasi yang berjalan sebelum role ada melewati GRANT EXECUTE; berikan di sini (idempoten).
  IF to_regprocedure('public.platform_start_trial(uuid)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.platform_start_trial(uuid) TO app_runtime;
  END IF;
  -- Pendaftaran mandiri (migrasi 0031, ADR 0022): satu-satunya cara role ini membuat tenant.
  IF to_regprocedure('public.platform_create_tenant(text, text)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.platform_create_tenant(text, text) TO app_runtime;
  END IF;
  -- Antrean job (migrasi 0002): SELECT/INSERT/UPDATE saja; riwayat dipangkas role owner.
  IF to_regclass('public.jobs') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.jobs FROM app_runtime;
  END IF;
  -- Autentikasi (migrasi 0003, ADR 0006): tanpa DELETE; log keamanan append-only (tanpa UPDATE).
  IF to_regclass('public.users') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.users, public.auth_sessions, public.auth_refresh_tokens,
      public.auth_password_resets FROM app_runtime;
    REVOKE TRUNCATE ON public.auth_throttles FROM app_runtime;
    REVOKE UPDATE, DELETE, TRUNCATE ON public.security_events FROM app_runtime;
  END IF;
  -- Foto profil (migrasi 0025): DELETE tetap ada, pengguna boleh menghapus fotonya.
  IF to_regclass('public.user_photos') IS NOT NULL THEN
    REVOKE TRUNCATE ON public.user_photos FROM app_runtime;
  END IF;
  -- IAM (migrasi 0033, ADR 0008): tanpa DELETE (soft delete); baris cakupan company yang di-purge ikut
  -- hilang lewat FK CASCADE, yang berjalan sebagai pemilik tabel.
  IF to_regclass('public.iam_roles') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.iam_roles, public.iam_memberships, public.iam_membership_roles,
      public.iam_membership_scopes FROM app_runtime;
  END IF;
  IF to_regclass('public.iam_invitations') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.iam_invitations FROM app_runtime;
  END IF;
  -- Tanggal kunci akuntansi (migrasi 0036): kunci yang hilang berarti semua periode terbuka.
  IF to_regclass('public.accounting_period_locks') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.accounting_period_locks FROM app_runtime;
  END IF;
  -- Jurnal dan pemetaan peran akun (migrasi 0040): draft dihapus lunak, yang terposting tidak pernah.
  IF to_regclass('public.accounting_journals') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.accounting_journals, public.accounting_journal_lines,
      public.accounting_account_roles FROM app_runtime;
  END IF;
  -- Outbox email global (migrasi 0004): SELECT/INSERT/UPDATE saja; baris lama dipangkas role owner.
  IF to_regclass('public.email_outbox') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.email_outbox FROM app_runtime;
  END IF;
  -- Lampiran (migrasi 0007, ADR 0009): tanpa DELETE (hapus = soft delete).
  IF to_regclass('public.attachments') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.attachments FROM app_runtime;
  END IF;
  -- Penomoran dokumen (migrasi 0010, ADR 0011): tanpa DELETE (soft delete; counter tak pernah dihapus).
  IF to_regclass('public.number_series') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.number_series, public.number_series_counters FROM app_runtime;
  END IF;
  -- Aktivasi modul (migrasi 0011, ADR 0012): tanpa DELETE (soft delete).
  IF to_regclass('public.tenant_modules') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.tenant_modules FROM app_runtime;
  END IF;
  -- Definisi field kustom (migrasi 0013, ADR 0014): tanpa DELETE (soft delete; key terhapus dicadangkan).
  IF to_regclass('public.custom_field_definitions') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.custom_field_definitions FROM app_runtime;
  END IF;
  -- Mata uang (migrasi 0014, ADR 0016): `currencies` global, hanya SELECT; kurs tanpa DELETE (soft delete).
  IF to_regclass('public.currencies') IS NOT NULL THEN
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.currencies FROM app_runtime;
  END IF;
  IF to_regclass('public.exchange_rates') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.exchange_rates FROM app_runtime;
  END IF;
  -- Notifikasi (migrasi 0015, ADR 0017): tanpa DELETE (soft delete).
  IF to_regclass('public.notifications') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.notifications, public.notification_preferences,
      public.notification_settings FROM app_runtime;
  END IF;
  -- Approval engine (migrasi 0017, ADR 0018): tanpa DELETE (soft delete); log aksi append-only.
  IF to_regclass('public.approval_requests') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.approval_flows, public.approval_flow_versions,
      public.approval_flow_routes, public.approval_flow_levels, public.approval_requests,
      public.approval_actions FROM app_runtime;
    REVOKE UPDATE ON public.approval_actions, public.approval_requests FROM app_runtime;
    -- Instance: hanya kolom keputusan yang boleh di-UPDATE (snapshot/dokumen/pengaju immutable).
    GRANT UPDATE (status, current_level, decided_at, updated_at, updated_by, version)
      ON public.approval_requests TO app_runtime;
  END IF;
  -- Audit trail (migrasi 0009, ADR 0010): append-only — induk hanya SELECT + INSERT; partisi (termasuk
  -- DEFAULT dan yang dibuat helper kelak) tanpa hak apa pun, akses hanya lewat induk.
  IF to_regclass('public.audit_log') IS NOT NULL THEN
    REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.audit_log FROM app_runtime;
    FOR part IN SELECT inhrelid::regclass FROM pg_inherits WHERE inhparent = 'public.audit_log'::regclass
    LOOP
      EXECUTE format('REVOKE ALL ON TABLE %s FROM app_runtime', part);
    END LOOP;
  END IF;
  -- MFA TOTP (migrasi 0005, ADR 0007): SELECT/INSERT/UPDATE saja (kode pemulihan hanya diberi used_at).
  IF to_regclass('public.user_mfa') IS NOT NULL THEN
    REVOKE DELETE, TRUNCATE ON public.user_mfa, public.mfa_recovery_codes,
      public.mfa_challenges FROM app_runtime;
  END IF;
END
$$;

-- Verifikasi akhir: gagal = skrip berhenti dengan error.
DO $$
BEGIN
  IF has_schema_privilege('public', 'public', 'CREATE')
     OR has_schema_privilege('app_runtime', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'schema public is still writable (CREATE) by PUBLIC or app_runtime';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.alembic_version'),
                                  'INSERT, UPDATE, DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify public.alembic_version';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.tenants'),
                                  'INSERT, UPDATE, DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify public.tenants';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.tenant_plans'),
                                  'INSERT, UPDATE, DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify public.tenant_plans';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.jobs'),
                                  'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE public.jobs';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.security_events'),
                                  'UPDATE, DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify public.security_events';
  END IF;
  IF EXISTS (
       SELECT FROM unnest(ARRAY['accounting_journals', 'accounting_journal_lines',
                                'accounting_account_roles']) AS t(name)
        WHERE has_table_privilege('app_runtime', to_regclass('public.' || t.name),
                                  'DELETE, TRUNCATE')) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE accounting journal tables';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.email_outbox'),
                                  'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE public.email_outbox';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.attachments'),
                                  'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE public.attachments';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.number_series'),
                                  'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.number_series_counters'),
                                     'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE number_series tables';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.currencies'),
                                  'INSERT, UPDATE, DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.exchange_rates'),
                                     'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify currencies / DELETE exchange_rates';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.tenant_modules'),
                                  'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE public.tenant_modules';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.custom_field_definitions'),
                                  'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE public.custom_field_definitions';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.notifications'),
                                  'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.notification_preferences'),
                                     'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.notification_settings'),
                                     'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE notification tables';
  END IF;
  IF to_regclass('public.approval_requests') IS NOT NULL AND (
       has_table_privilege('app_runtime', to_regclass('public.approval_requests'), 'UPDATE, DELETE, TRUNCATE')
       OR has_table_privilege('app_runtime', to_regclass('public.approval_flows'), 'DELETE, TRUNCATE')
       OR has_table_privilege('app_runtime', to_regclass('public.approval_flow_versions'), 'DELETE, TRUNCATE')
       OR has_table_privilege('app_runtime', to_regclass('public.approval_flow_routes'), 'DELETE, TRUNCATE')
       OR has_table_privilege('app_runtime', to_regclass('public.approval_flow_levels'), 'DELETE, TRUNCATE')
       OR has_table_privilege('app_runtime', to_regclass('public.approval_actions'),
                              'UPDATE, DELETE, TRUNCATE')
       OR has_column_privilege('app_runtime', to_regclass('public.approval_requests'),
                               'document_id', 'UPDATE')
       OR has_column_privilege('app_runtime', to_regclass('public.approval_requests'),
                               'route_snapshot', 'UPDATE')
       OR has_column_privilege('app_runtime', to_regclass('public.approval_requests'),
                               'submitted_by', 'UPDATE')
       OR NOT has_column_privilege('app_runtime', to_regclass('public.approval_requests'),
                                   'status', 'UPDATE')) THEN
    RAISE EXCEPTION 'app_runtime can still modify approval tables beyond the allowed grants';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.audit_log'),
                                  'UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'), false) THEN
    RAISE EXCEPTION 'app_runtime can still modify public.audit_log';
  END IF;
  IF to_regclass('public.audit_log') IS NOT NULL AND EXISTS (
       SELECT FROM pg_inherits i
        WHERE i.inhparent = 'public.audit_log'::regclass
          AND has_table_privilege('app_runtime', i.inhrelid,
                                  'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')) THEN
    RAISE EXCEPTION 'app_runtime has privileges on audit_log partitions (access must go via the parent)';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.users'),
                                  'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.auth_sessions'),
                                     'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.auth_refresh_tokens'),
                                     'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.auth_password_resets'),
                                     'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE auth tables';
  END IF;
  IF EXISTS (
       SELECT FROM pg_class c
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND c.relname LIKE 'iam\_%'
          AND has_table_privilege('app_runtime', c.oid, 'DELETE, TRUNCATE')) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE iam tables';
  END IF;
  IF COALESCE(has_table_privilege('app_runtime', to_regclass('public.user_mfa'),
                                  'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.mfa_recovery_codes'),
                                     'DELETE, TRUNCATE'), false)
     OR COALESCE(has_table_privilege('app_runtime', to_regclass('public.mfa_challenges'),
                                     'DELETE, TRUNCATE'), false) THEN
    RAISE EXCEPTION 'app_runtime can still DELETE/TRUNCATE MFA tables';
  END IF;
END
$$;

-- Password (opsional): dibaca dari environment variable APP_RUNTIME_DB_PASSWORD (psql >= 15, tidak lewat argv),
-- atau dari variabel psql `app_runtime_password`. Tidak pernah ditulis di file/log.
\if :{?app_runtime_password}
\else
\getenv app_runtime_password APP_RUNTIME_DB_PASSWORD
\endif
\if :{?app_runtime_password}
ALTER ROLE app_runtime PASSWORD :'app_runtime_password';
\endif
