"""Acceptance cases consume the planner and measured results, never drive its rules."""
import argparse
from dataclasses import dataclass
import time

from . import checks  # noqa: F401
from .core import CHECKS, plan
from .runner import HISTORY, execute, publish
from .sources import inventory, registry


@dataclass(frozen=True)
class Case:
    component: str
    owner: str
    detects: str
    limits: str
    tests: dict[str, tuple[str, ...]]


CASES = (
    Case("stock-perpetuals", "Perpétuos de ações e TradFi", "Mistura de listagens, relógios, fundos ou autorização",
         "Catálogos e preços públicos. Equivalências, profundidade e contas simuladas.", {
        "stock-perpetuals": ("test_selection_identical_to_quantinsight_and_compact_restore",
                             "test_joint_intent_and_boundaries", "test_mixed_capture_and_identity",
                             "test_automatic_bybit_full_traversal", "test_paper_initial_margin_and_wallet",
                             "test_system_mixed_public_cache_without_legacy_ledger",
                             "test_accepted_console_preview_and_all_bybit", "test_sweep_180_days",
                             "test_all_bingx_and_strict_individual_stocks", "test_bingx_console_list_and_all",
                             "test_real_bingx_last_mark_funding_and_depth", "test_bingx_three_public_native_studies",
                             "test_bingx_system_uses_only_selected_book",
                             "test_automatic_public_refresh_and_elapsed_sessions",
                             "test_bingx_three_simulated_transports_use_native_units",
                             "test_independent_native_studies", "test_partial_cancel_restart_dedupe_reduction_and_net",
                             "test_close_only_during_pause_then_first_reopening",
                             "test_simulated_live_bybit_bingx_and_missing_funding"),
        "destination": ("research/StockReport.test.tsx",)}),
    Case("research", "Saída por ROI", "Preço antecipado, alvo duplicado ou alteração externa ignorada",
         "Simulação offline com livro local e transportes fictícios.", {
        "margin-roi": ("test_table", "test_intrabar_and_costs", "test_paper", "test_shadow_margin_cap",
                       "test_leveraged_request_frozen_both_sides_and_timer",
                       "test_factory_default_is_independent_of_paper_and_survives_resume",
                       "test_one_x_by_default_with_venue_leverage_only_on_monitor",
                       "test_engine_compounding_and_exact_reinvestment_after_losses",
                       "test_same_curve_alternating_long_short_and_no_implicit_fallback",
                       "test_liquidation_has_priority_over_intrabar_tp_and_does_not_reopen",
                       "test_stale_workers_only_block_new_leverage_requests",
                       "test_same_policy_compiles_on_independent_mss_and_sweep", "test_minute_execution_clock",
                       "test_native_composition", "test_imported_isolated", "test_cancel_lost_before_timer",
                       "test_partial_and_replacement", "test_edited_target_never_cancelled",
                       "test_target_parity_across_transports", "test_replaced_lot_cannot_inherit_a_timer",
                       "test_roi_editor_reaches_bingx_preview_after_retry",
                       "test_missing_book", "test_partial_history_during_exploration", "test_invalid_market_header",
                       "test_bybit_controller_and_factory_without_bingx_history", "test_bybit_without_portfolio_tape_metadata",
                       "test_retry_preserves_bybit_without_replay_worker", "test_gap_does_not_relax_frozen_leverage",
                       "test_replay_source_change_preserves_distance_retry",
                       "test_replay_source_change_keeps_bound_replay_strict",
                       "test_distance_retry_rejects_tampering_and_incompatible_contracts",
                       "test_manifest_coverage_is_independent_from_leverage",
                       "test_history_change_before_confirmation", "test_offline_history_check",
                       "test_full_request_and_confirmation", "test_changed_account", "test_missing_side",
                       "test_rank_slots_duplicates_funding_and_tie", "test_expiry_depth_partial_and_temporal",
                       "test_monitor_requires_matching_replay_and_frozen_allocation", "test_replay_gate_end_to_end", "test_max_not_current",
                       "test_external_partial_or_full_reduction_with_target")}),
    Case("orbit", "Interface", "Perda de renderização ou de estado da janela", "SSR e modelo. Faltam temas e tecnologias assistivas.", {
        "render": ("strategies/visual/StrategyOrb.test.tsx", "workspace/model.test.ts")}),
    Case("console", "Console", "Conta enviada diverge da escolhida", "Resolução e confirmação simuladas.", {
        "destination": ("strategies/SweepV6.test.tsx", "strategies/control/campaignStart.test.ts", "research/submitResearch.test.ts")}),
    Case("research", "Research", "Limite estrito relaxado ou valor explícito perdido", "Perfil local, sem chamada ao modelo.", {
        "sweep-pipeline": ("factory", "monitor"),
        "profile-contract": ("test_archived_campaign_exports_its_own_results_while_another_runs",
                             "test_pf_is_exclusive_and_drawdown_is_inclusive", "test_manifest_boundaries_precision_and_explicit_values",
                             "test_equal_shares_and_redundant_percentage_must_agree_exactly"),
        "whatif-ledger": ("test_separate_base_and_proofs", "test_sweep_v6a_actual_fills_funding_and_sizing",
                          "test_native_mcp_receipt_factory_and_elimination", "test_stale_bingx_workers_block_then_retry_to_live_preview"),
        "whatif-parity": ()}),
    Case("databank", "Databank", "Período deslocado ou precisão alterada", "Recibos, sem executar o motor licenciado.", {
        "native-report": ("test_precision_fallback_moved_period_gaps_and_unconfirmed_data",)}),
    Case("databank", "Databank e Monitor", "Membro alterado ou incompatível com o destino", "Sem ativar carteira ou validar permissões externas.", {
        "alg-portfolio": ("test_untrusted_and_revision", "test_prompt_scope_and_no_double_scale",
                          "test_future_data_margin_and_eof", "test_simultaneous_restart_funding_expiry_and_reversal",
                          "test_oneway_hedge_and_protected_partial", "test_ambiguous_order_blocks_double_delivery",
                          "test_public_feed_closed_only_and_settlement_required", "test_shadow_and_primary_commit_together",
                          "test_virtual_pause_gross_and_snapshot_change", "test_real_bingx_encoder_in_simulation_only",
                          "test_cancel_only_owned_partial",
                          "test_reject_external_stale_or_unauthorized"),
        "native-report": ("test_monitor_issues_follow_reference_in_entry_and_stored_exit_sizing",
                          "test_by_id_keeps_native_risk_and_discards_result_if_operator_edited_member",
                          "test_original_member_ids_checked_individually_with_partial_data_and_failure")}),
    Case("clock", "Dados", "Dado futuro incluído após retomada", "Relógio simulado, sem túnel.", {
        "entry-clock": ("test_checkpoint_matches_incremental_and_excludes_future",)}),
    Case("clock", "Dados", "Ausência convertida em zero ou revisão retroativa", "Série sintética.", {
        "entry-clock": ("test_missing_is_not_zero_and_revision_is_causal",)}),
    Case("filter-study", "Pesquisa quantitativa", "Ajuste ou rótulo cruza o corte", "Datas declaradas de ajuste.", {
        "study-contract": ("test_future_fit_and_overlapping_labels_rejected",)}),
    Case("filter-study", "Mineração", "Orçamento desigual ou amostra já explorada", "Busca em grade fixa.", {
        "study-contract": ("test_equal_budget_counts_duplicates_and_explored_holdout",)}),
    Case("filter-study", "Seleção", "Remoção retrospectiva de rejeitadas", "Painel fornecido congelado.", {
        "study-contract": ("test_filter_keeps_rejections_and_does_not_retrain_on_outcomes",
                           "test_comparison_freezes_lifetime_and_thresholds_using_training_only")}),
    Case("ranking", "Alocação", "Seleção depende da ordem dos arquivos", "Conflito simulado, sem extrapolar retorno.", {
        "accounting": ("test_ranking_reversing_file_order_and_no_duplicate_charge",)}),
    Case("execution", "Risco", "Reservas concorrentes excedem o orçamento", "Ordens, reduções e parciais locais.", {
        "capacity": ("test_active_order_allows_committed_next_signal_without_waiting_or_overallocating",
                     "test_worker_enforces_existing_manual_reservations_partial_fills_and_reductions")}),
    Case("execution", "Execução", "Duplicação após confirmação parcial ou incerta", "Destinos simulados.", {
        "delivery": ("test_duplicate_receipts_exact_variant_and_timeout_recovery",),
        "manual": ("test_gtc_partial_survives_confirmation_ttl_and_residual_cancel",
                     "test_ambiguous_ack_recovers_without_redelivery_cancel_only_own")}),
    Case("execution", "Ordens manuais", "Exigência de monitor ou reenvio após confirmação ambígua", "Sem conta real.", {
        "manual": ("test_open_reduce_and_close_with_monitor_off", "test_ambiguous_ack_recovers_without_redelivery_cancel_only_own",
                     "test_sizes_by_observed_side_and_rounds_to_contract_lot_without_committing")}),
    Case("execution", "Contabilidade", "Taxa debitada duas vezes", "Livro sintético, sem curva completa de posições abertas.", {
        "accounting": ("test_fee_charged_twice_detected",)}),
    Case("execution", "Persistência", "Migração perde vínculo com a conta original", "Bancos temporários.", {
        "recovery": ("test_new_worker_migrates_old_ledger_and_read_only_status_needs_no_migration",
                     "test_registry_changes_keep_orders_and_funding_on_the_original_account")}),
    Case("execution", "Desempenho", "Fila envia decisão vencida ou perde ponto de retomada", "Atrasos injetados. Falta carga representativa.", {
        "delivery": ("test_slow_bingx_signal_batch_resumes_from_last_decided_receipt",
                     "test_signal_expiring_while_waiting_for_stream_is_not_dispatched",
                     "test_pre_dispatch_deadline_is_checked_after_the_publisher_read")}),
    Case("strategy-monitor", "Saúde", "Veto atribuído à carteira ou variante errada ou dependente do lote", "Ledgers temporários e sinais sintéticos.", {
        "strategy-health": ("test_open_first_loss_restart_scope_and_variant_isolation",
                            "test_intent_is_automatic_idempotent_and_separate_from_profile",
                            "test_shared_catalog_closed_daily_incremental_and_funding",
                            "test_both_destinations_scope_baseline_and_dedicated_heartbeat",
                            "test_paper_t0_no_backdating_or_lookahead",
                            "test_bybit_depth_requires_reference_and_preserves_bingx_semantics",
                            "test_bybit_dedicated_paired_capture_through_native_exit",
                            "test_persistence_matches_incremental_on_every_batch_partition",
                            "test_batch_breach_after_restart_is_not_backdated_or_recounted",
                            "test_observe_does_not_write_source_and_resumes_exactly_once",
                            "test_power_staleness_account_change_and_native_handoff",
                            "test_released_slot_compounds_independently",
                            "test_engine_capture_cannot_change_dispatch_or_depth_refusal",
                            "test_service_session_exit_restart_and_native_handoff",
                            "test_sqlite_wal_permissions_on_disposable_copy",
                            "test_contemporaneous_t0_cursor_single_writer_and_exit",
                            "test_flows_no_artificial_pnl_and_utc_revisions",
                            "test_wallet_and_futures_are_never_summed_or_booked_as_trading_pnl",
                            "test_context_uid_and_worker_stop",
                            "test_conflicts_disappearance_and_atomic_recovery",
                            "test_identical_until_first_veto_and_exclusive_funding",
                            "test_controlled_depth_and_irreversible_gap_until_backfill",
                            "test_historical_p0_has_no_retroactive_veto_or_cross_variant_votes",
                            "test_bingx_simulated_monitor_cannot_dispatch_or_redirect_blocked_winner"),
        "health-runtime": ("test_pure_checkpoint_contract", "test_paper_monitor_keeps_other_contract_and_expiry"),
        "risk-ui": ("system/health.test.ts",)}),
    Case("runtime", "QuantInsight", "Origem diferente da configurada ou mudança nos sinais, dados ou preços",
         "Worker e motor locais com candles sintéticos, arquivos públicos e transporte simulado.", {
        "quantinsight-runtime": ("test_consumer_imports_resolve_inside_selected_source",
                                 "test_occ_batch_replay_and_native_ids",
                                 "test_controller_propagates_lite_default_and_explicit_override",
                                 "test_missing_runtime_cannot_use_a_controller_from_pythonpath",
                                 "test_registry_fixture_gate_anchor_and_truncation",
                                 "test_balanced_flags_are_exactly_the_native_ast_and_ignore_bos",
                                 "test_two_hour_closed_wicks_give_directional_receipts_and_honor_close_deadline",
                                 "test_real_aligned_reconciled_eth_matches_archive_cashflows",
                                 "test_public_capture_has_no_retroactive_heatmap",
                                 "test_bingx_book_uses_local_environment_and_exchange_time")}),
    Case("distribution", "Distribuição", "ZIP íntegro contém fonte antiga", "Arquivo de teste. Instalação em macOS pendente.", {
        "zip": ("test_valid_old_payload_is_not_current_source", "test_reproducible_atomic_build")}),
    Case("validation", "Validação", "Capacidade desconhecida aprovada ou roteamento pelo nome", "Registro e contratos locais.", {
        "planner": ("test_new_capability_and_indirect_dependents_by_contract", "test_unknown_effect_and_missing_contract_cannot_be_approved",
                    "test_shared_rounding_code_requires_each_affected_decision_and_matching_pairs",
                    "test_visual_only_and_reclassification_without_rename")}),
)


def declaration(names):
    return dict(schema=1, kind="synthetic", base={}, candidate={}, declared={name: [] for name in names})


def evaluate(case, doc, results):
    selected = {t["check"]: t for t in doc["tasks"] if t["action"] != "skip"}
    missing, failures = [], list(doc["issues"])
    if case.component == "orbit" and any(t["axis"] != "technical" for t in selected.values()):
        failures.append("plano visual pede evidência de mercado")
    for name, tests in case.tests.items():
        row = results.get(name, {})
        if name not in selected or row.get("status") == "fail":
            failures.append(name)
        elif selected[name]["action"] == "pending" or row.get("status") != "pass":
            missing.append(name)
        passed = row.get("data", {}).get("cases", [])
        for test in tests:
            if not any(t == test or t.endswith("." + test) for t in passed):
                missing.append(test)
    return dict(component=case.component, owner=case.owner, detects=case.detects, limits=case.limits,
                selected=sorted(selected), tests=case.tests, failures=failures, missing=missing,
                status="fail" if failures else "pending" if missing else "pass")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exclude", action="append", default=[], choices=sorted({c.component for c in CASES}))
    args = parser.parse_args()
    cases = [c for c in CASES if c.component not in args.exclude]
    if not cases:
        parser.error("Selecione ao menos um componente para validar.")
    components = registry()
    info = inventory(components)
    specs = [spec for spec, _ in CHECKS.values()]
    now = int(time.time())
    change = declaration(c.component for c in cases)
    doc = plan(change, components, info, specs, now=now)
    key, report = execute(doc, change, [], now, unchanged=lambda: inventory(registry())["sources"] == info["sources"])
    results = {r["check"]: r for r in report["results"]}
    rows = [evaluate(c, plan(declaration([c.component]), components, info, specs, now=now), results) for c in cases]
    matrix = publish(HISTORY / "matrices", dict(schema=1, report=key, cases=rows))
    count = sum(r["status"] == "pass" for r in rows)
    print(f"# Aceite do Syfra · {count}/{len(rows)} contratos demonstrados\n")
    if args.exclude:
        print("Componentes fora do escopo", ", ".join(args.exclude))
    print("Planos individuais e execução conjunta sem cache. Os responsáveis são áreas funcionais.")
    print("Cada linha exige os testes indicados no [índice](v1/matrices/" + matrix + ".json). "
          "O [relatório](v1/" + key + ".json) registra versões, testes e falhas.\n")
    print("A matriz usa simulação local. Replays de pares, observações e o ZIP de entrega precisam de insumos próprios. "
          "Consulte também a [demonstração](demonstracao.md). Nenhuma autorização financeira.\n")
    print("| Nº | Área | Regressão avaliada | Verificadores | Resultado | Alcance |")
    print("|---|---|---|---|---|---|")
    for i, row in enumerate(rows, 1):
        detail = ", ".join(row["failures"] + row["missing"])
        print(f'| {i} | {row["owner"]} | {row["detects"]} | {", ".join(row["tests"])} | '
              f'{row["status"]} {detail} | {row["limits"]} |')
    return int(count != len(rows) or bool(doc["issues"]) or any(r["status"] == "fail" for r in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
