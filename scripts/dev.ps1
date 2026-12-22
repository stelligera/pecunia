param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('check', 'engine', 'gui')]
    [string]$Command,
    [int]$GuiSeconds = 0
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$BasePython = Join-Path $Root '.local\python-3.14.10\tools\python.exe'

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

Push-Location -LiteralPath $Root
try {
    switch ($Command) {
        'check' {
            & (Join-Path $PSScriptRoot 'environment.ps1') -Python $BasePython
            if ($LASTEXITCODE -ne 0) { throw 'Pinned Windows environment check failed.' }
            Invoke-Checked $Python @('-B', '-E', '-s', 'scripts/check_repository.py')
            foreach ($File in Get-ChildItem -LiteralPath 'web' -File -Filter '*.js') {
                Invoke-Checked node @('--check', $File.FullName)
            }
            Invoke-Checked node @('tests/test_frontend.cjs')
            Invoke-Checked node @('tests/test_i18n.cjs')
            Invoke-Checked node @('--test', 'tests/test_theme.cjs', 'tests/test_gui_infrastructure.cjs')
        }
        'engine' {
            # An explicit list makes the public engine gate reproducible and prevents unrelated test discovery.
            $Modules = @(
                'storage', 'profiles', 'storage_recovery', 'app', 'private_folder', 'movements',
                'settings', 'transfers', 'delete_preview', 'delete_confirm', 'import_delete_preview',
                'import_delete_confirm', 'import_inspect', 'import_mapping', 'import_preview',
                'import_suggestions', 'import_commit', 'import_commit_links', 'import_commit_plans',
                'plans_match', 'plans_confirm', 'plans_confirm_transfers', 'plans_unmatch', 'plans_save',
                'plans_save_transfers', 'plans_update_transfers', 'plans_delete', 'plans_read', 'balances', 'movements_read', 'settings_read', 'projected_balances', 'reports', 'savings_report', 'category_report', 'last_imports', 'exports', 'plain_profiles', 'profile_protection', 'profile_password_change', 'avatar', 'profile_metadata', 'profile_deletion', 'backup', 'backup_inspection', 'backup_restore', 'backup_settings', 'auto_backup', 'backup_retention'
                'session', 'auto_open', 'access_orchestration', 'temporary_connections', 'sensitive_profile_orchestration', 'state_snapshot', 'session_runtime', 'sidebar_preferences', 'http_access', 'http_interface', 'http_profile_api', 'journal_maintenance', 'accounting_reads', 'http_accounting',
                'file_imports', 'file_backups', 'http_files', 'http_persistent', 'languages', 'updates', 'update_network', 'handoff'
            ) | ForEach-Object { "tests.test_$_" }
            Invoke-Checked $Python (@('-B','-E','-s','-W','error::ResourceWarning','-m','unittest') + $Modules + '-v')
        }
        'gui' {
            if ($GuiSeconds -le 0) { throw 'Supply -GuiSeconds with the useful execution budget approved for this selection.' }
            # Responsibilities are mapped in tests/gui_preview/COVERAGE.md.
            # Keep the order and sequential execution: browser workflows share the qualified toolchain.
            $Suites = @(
                'tests/test_gui_visual_accessibility.cjs', 'tests/test_gui_controls_accessibility.cjs',
                'tests/test_gui_large_tables_accessibility.cjs', 'tests/test_gui_avatar_png.cjs',
                'tests/test_gui_avatar_remove.cjs', 'tests/test_gui_profiles.cjs',
                'tests/test_gui_profile_and_recovery.cjs',
                'tests/test_gui_session_refresh.cjs',
                'tests/test_gui_accounting.cjs', 'tests/test_gui_preview.cjs',
                'tests/test_gui_editor_boundaries.cjs',
                'tests/test_gui_notifications.cjs',
                'tests/test_gui_interaction_contracts.cjs', 'tests/test_gui_modal_transitions.cjs',
                'tests/test_gui_validation_feedback.cjs', 'tests/test_gui_field_validation.cjs', 'tests/test_gui_date_entry.cjs', 'tests/test_gui_table_sorting.cjs', 'tests/test_gui_combined_view.cjs', 'tests/test_gui_table_resizing.cjs', 'tests/test_gui_sticky_controls.cjs', 'tests/test_gui_printing.cjs',
                'tests/test_gui_accessible_layout.cjs', 'tests/test_gui_sidebar.cjs',
                'tests/test_gui_typography.cjs', 'tests/test_gui_css_palette.cjs', 'tests/test_gui_auto_backup_notices.cjs', 'tests/test_gui_settings_refinements.cjs',
                'tests/test_gui_journal_maintenance.cjs',
                'tests/test_gui_runtime.cjs', 'tests/test_gui_files.cjs', 'tests/test_gui_language_extension.cjs',
                'tests/test_gui_about_updates.cjs',
                'tests/test_i18n.cjs',
                'tests/test_theme.cjs', 'tests/test_gui_infrastructure.cjs',
                'tests/gui_preview/supervisor_checks.cjs',
                'tests/test_overflow_diagnostics.cjs', 'tests/test_engine_state.cjs',
                'tests/test_engine_accounting.cjs', 'tests/test_engine_files.cjs'
            )
            $PreviousEvidence = $env:PECUNIA_GUI_EVIDENCE
            try {
                $Base = if ($PreviousEvidence) { $PreviousEvidence } else { Join-Path $Root '.local/tools/test-runs/gui' }
                $Run = Get-Date -Format 'yyyyMMdd-HHmmss-ffff'
                $env:PECUNIA_GUI_EVIDENCE = Join-Path $Base $Run
                New-Item -ItemType Directory -Path $env:PECUNIA_GUI_EVIDENCE -ErrorAction Stop | Out-Null
                Invoke-Checked $Python (@('-B', '-E', '-s', 'scripts/gui_supervisor.py', '--directory',
                    (Join-Path $env:PECUNIA_GUI_EVIDENCE 'supervised'), '--seconds', [string]$GuiSeconds) + $Suites)
            } finally {
                $env:PECUNIA_GUI_EVIDENCE = $PreviousEvidence
            }
        }
    }
} finally {
    Pop-Location
}
