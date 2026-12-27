SET XACT_ABORT ON;
BEGIN TRANSACTION;
IF COL_LENGTH('dbo.hint_logs', 'source') IS NULL
    ALTER TABLE dbo.hint_logs ADD source NVARCHAR(30) NULL;
IF COL_LENGTH('dbo.hint_logs', 'original_text') IS NULL
    ALTER TABLE dbo.hint_logs ADD original_text NVARCHAR(2000) NULL;
IF COL_LENGTH('dbo.hint_logs', 'expires_at') IS NULL
    ALTER TABLE dbo.hint_logs ADD expires_at DATETIME2 NULL;
IF COL_LENGTH('dbo.hint_logs', 'handled_at') IS NULL
    ALTER TABLE dbo.hint_logs ADD handled_at DATETIME2 NULL;
IF COL_LENGTH('dbo.hint_logs', 'parent_hint_id') IS NULL
    ALTER TABLE dbo.hint_logs ADD parent_hint_id INT NULL;
IF COL_LENGTH('dbo.hint_logs', 'round_number') IS NULL
    ALTER TABLE dbo.hint_logs ADD round_number INT NOT NULL CONSTRAINT DF_hint_round DEFAULT (1);
IF COL_LENGTH('dbo.hint_logs', 'guidance_goal') IS NULL
    ALTER TABLE dbo.hint_logs ADD guidance_goal NVARCHAR(2000) NULL;
IF COL_LENGTH('dbo.hint_logs', 'expected_response') IS NULL
    ALTER TABLE dbo.hint_logs ADD expected_response NVARCHAR(2000) NULL;
IF COL_LENGTH('dbo.hint_logs', 'evaluation_status') IS NULL
    ALTER TABLE dbo.hint_logs ADD evaluation_status NVARCHAR(30) NULL;
IF COL_LENGTH('dbo.hint_logs', 'evaluation_reason') IS NULL
    ALTER TABLE dbo.hint_logs ADD evaluation_reason NVARCHAR(2000) NULL;
IF COL_LENGTH('dbo.hint_logs', 'evaluated_at') IS NULL
    ALTER TABLE dbo.hint_logs ADD evaluated_at DATETIME2 NULL;
IF COL_LENGTH('dbo.transcripts', 'relevance_status') IS NULL
    ALTER TABLE dbo.transcripts ADD relevance_status NVARCHAR(20) NULL;

-- 动态批次使新增列在编译时可见。旧发言无法推断评分状态。
EXEC(N'UPDATE dbo.hint_logs SET expires_at = DATEADD(second,120,created_at)
       WHERE status = ''candidate'' AND expires_at IS NULL;');
IF OBJECT_ID('dbo.FK_hint_parent','F') IS NULL
    EXEC(N'ALTER TABLE dbo.hint_logs ADD CONSTRAINT FK_hint_parent
           FOREIGN KEY(parent_hint_id) REFERENCES dbo.hint_logs(id);');
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID('dbo.hint_logs') AND name='uq_hint_active')
    EXEC(N'CREATE UNIQUE INDEX uq_hint_active ON dbo.hint_logs(meeting_id,dedupe_key)
           WHERE source = N''multimodal'' AND status IN (N''generating'',N''candidate'',N''sending'');');
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID('dbo.hint_logs') AND name='uq_hint_parent')
    EXEC(N'CREATE UNIQUE INDEX uq_hint_parent ON dbo.hint_logs(parent_hint_id)
           WHERE parent_hint_id IS NOT NULL;');
COMMIT TRANSACTION;
