"use strict";
const byId = (id) => document.getElementById(id);
const num = (value) => {
  if (value === null || value === undefined || typeof value === "boolean" || String(value).trim() === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};
const pt = (n, digits = 0) => num(n) === null ? "—" : num(n).toLocaleString("pt-BR", {minimumFractionDigits:digits, maximumFractionDigits:digits});
const price = n => num(n) === null ? "—" : num(n).toLocaleString("pt-BR", {maximumSignificantDigits:9});
const money = n => pt(n,2);
const pct = n => num(n) === null ? "—" : pt(n,2) + "%";
const stamp = value => {
  if (value == null || value === "") return null;
  const n = typeof value === "number" || /^\d{10,13}$/.test(String(value)) ? Number(value) : null;
  const t = n === null ? Date.parse(value) : (n < 1e12 ? n*1000 : n);
  return Number.isFinite(t) && Number.isFinite(new Date(t).getTime()) ? t : null;
};
const localeTime = value => {
  const t=stamp(value);
  return t===null ? "—" : new Date(t).toLocaleString("pt-BR", {hour:"2-digit",minute:"2-digit",day:"2-digit",month:"2-digit"});
};
const write = (id, s) => { byId(id).textContent = s; };
const labels = {stale:"Sem atualização", completed_with_errors:"Concluído com falhas",
  no_closed_trades:"Sem operações encerradas",no_losing_trades_for_finite_pf:"Sem perdas para calcular PF finito",
  incomplete_oos_ledger:"Contabilidade incompleta", "profit_factor_not_above_1.2":"PF abaixo do critério",
  max_drawdown_exceeds_20_pct:"Drawdown acima de 20%",incomplete_contiguous_last_history:"Histórico de preços incompleto",
  decision_deadline_missed:"Prazo da decisão excedido",no_eligible_sweep:"Sem sweep elegível",no_confirmed_mss_2h:"Sem MSS de 2h confirmado",
  no_nearest_wick_rejection:"Sem rejeição por pavio na zona mais próxima",sweep_search_incomplete:"Cobertura parcial das zonas de liquidez",
  intrabar_zone_change:"Atualização da zona durante o candle tornou a interação ambígua",
  sweep_frame_missing:"Avaliação de sweep ausente no momento da decisão",
  sweep_frame_wrong_close:"Avaliação de sweep pertence a outro fechamento",
  sweep_frame_published_late:"Avaliação de sweep publicada após o corte da decisão",
  last_candle_received_after_deadline:"Candle LAST recebido após o prazo de decisão",
  bybit_kline_request_failed:"Falha na consulta de candles da Bybit",
  open_candle:"Candle ainda aberto",right_confirmed_pivot_warmup:"Aguardando barras para confirmar os pivôs",
  source_candle_gap:"Lacuna nas barras usadas para calcular os pivôs",price_gap:"Lacuna na série de preços",
  missing_zones:"Zonas de liquidez ausentes",zone_book_mismatch:"Zona de outro mercado ou contrato",
  zone_clock_provenance_mismatch:"Relógio da zona incompatível com o candle",price_basis_mismatch:"Bases de preço incompatíveis",
  zone_not_known_at_bar_open:"Zona publicada após a abertura",zone_frame_not_known_at_bar_open:"Conjunto de zonas publicado após a abertura",
  zone_expired_within_bar:"Validade da zona terminou durante o candle",zone_frame_validity_elapsed:"Validade do conjunto de zonas encerrada",
  configuration_not_known_at_open:"Configuração do detector indisponível na abertura",
  pivot_candle_ttl_elapsed:"Validade do candle de pivô encerrada",opening_reference_inside_zone:"Preço de abertura dentro da zona",
  atr_warmup_or_late:"ATR em aquecimento ou indisponível no corte",atr_zero:"ATR igual a zero",
  episode_capacity:"Limite de interações simultâneas com zonas atingido",
  coverage_missing_at_open:"Cobertura de zonas ausente na abertura",coverage_lease_gap:"Intervalo sem cobertura válida",
  coverage_corrected_after_first_price_receipt:"Cobertura revisada após a primeira observação do preço",
  coverage_publication_limit:"Limite de publicações de zonas atingido",coverage_source_slot_gap:"Falta uma publicação de zonas no intervalo",
  coverage_missing_final_source_slot:"Falta a publicação final de zonas",coverage_source_mismatch_or_unavailable:"Fonte de zonas divergente ou indisponível",
  sweep_context_unavailable:"Dados de sweep insuficientes",opening_pivot_zones_unavailable:"Zonas indisponíveis na abertura",
  incomplete_derivative_history_at_price_candidate:"Histórico de OI, CVD ou funding incompleto em uma rejeição por pavio",
  opening_heatmap_unavailable:"Sem heatmap válido publicado até a abertura",incomplete_heatmap_sweep_history:"Cobertura histórica insuficiente dos sweeps no heatmap",
  mark_candle_unavailable:"Candle MARK indisponível",heatmap_clock_incompatible:"Relógio do heatmap incompatível",last_candle_unavailable_by_deadline:"Candle LAST ausente no prazo de decisão",
  metadata_not_known_at_interval_open:"aguardando intervalo com metadados coletados antes da abertura",missing_aligned_trade_mark_or_oi:"aguardando dados alinhados de preço e OI",
  unlocalized_initial_oi:"aguardando formação das primeiras zonas",stale_native_metadata:"metadados vencidos",native_heatmap_unavailable:"heatmap nativo indisponível",
  warmup:"Em aquecimento",valid:"Disponível", partial:"Cobertura parcial",ambiguous:"Dados ambíguos",
  incomplete_window:"Janela de fluxo incompleta",conflicting_oi_evidence:"Observações de OI conflitantes",
  oi_change_pct_unavailable:"Variação de OI indisponível",cvd_normalized_delta_unavailable:"Sem CVD de 2h válido",funding_rate_unavailable:"Funding realizado indisponível",
  flow_funding_capture_pending:"Aguardando a coleta de fluxo e funding",derivatives_identity_mismatch:"Recibo incompatível com o contrato ou fechamento",
  derivatives_unavailable:"Dados de derivativos indisponíveis",derivatives_not_available_at_decision:"Dados de derivativos chegaram após a decisão",
  no_ranked_wick_rejection:"Sem rejeição por pavio na zona selecionada",oi_expansion_below_threshold:"Expansão de OI abaixo de 0,05%",cvd_direction_unconfirmed:"CVD de 2h não confirma o lado",adverse_realized_funding:"Funding realizado desfavorável",
  opposing_wick_rejections:"Rejeição nas duas direções", running:"Em execução",completed:"Concluído",complete:"Concluído",starting:"Iniciando",queued:"Na fila",idle:"Em espera",waiting:"Em espera",waiting_for_approved:"Aguardando aprovação",waiting_for_approval:"Aguardando aprovação",waiting_for_candidates:"Aguardando candidatas",waiting_for_strategies:"Aguardando estratégias",waiting_approval:"Aguardando aprovação",waiting_for_factory:"Aguardando Factory",not_started:"Aguardando início",paused:"Pausado",stopped:"Parado",blocked:"Bloqueado",failed:"Falhou",error:"Erro",degraded:"Parcial",unavailable:"Indisponível",ready:"Pronto",active:"Ativo",offline:"Desconectado",unknown:"Desconhecido",pass:"Aprovada",approved:"Aprovada",fail:"Reprovada",rejected:"Reprovada",paper:"Paper",long:"Long",short:"Short",buy:"Compra",sell:"Venda"};
for (const tf of ["2h", "4h"]) {
  labels["mss_cooldown_"+tf]="Espera após MSS de "+tf;
  labels["near_protected_swing_"+tf]="Preço próximo ou além do nível de MSS de "+tf;
  labels["mss_wick_candidate_"+tf]="Possível MSS de "+tf;
  labels["mss_protected_level_unavailable_"+tf]="Nível estrutural de "+tf+" indisponível";
  labels["mss_context_unavailable_"+tf]="Contexto de "+tf+" indisponível";
}
const describe = v => v ? (labels[String(v).toLowerCase()] || String(v).replaceAll("_"," ")) : "—";
let data = null, activeTab = "results", history = [], request = null, latestSuccess = null;
const plain = (v) => (v===null || v===undefined || v==="") ? "—" : String(v);
function drawBubbles(a,b) {
  const el=byId("bubbles");el.replaceChildren();
  const vals=[a,b]; const total=(a??0)+(b??0);
  if (a===null || b===null || total<=0) {
    const empty=document.createElement("span");empty.className="empty-chart";empty.textContent="—";el.append(empty);return;
  }
  const parts=vals.map(v=>Math.sqrt(v/total)), space=el.clientWidth-5;
  const scale=Math.min(el.clientHeight-3,space/(parts[0]+parts[1]));
  for (const [i,part] of parts.entries()) {
    if (!part) continue;
    const bubble=document.createElement("span");bubble.className="bubble "+["done","pending"][i];
    const size=Math.max(1,scale*part);bubble.style.width=size+"px";bubble.style.height=size+"px";el.append(bubble);
  }
}
function plot() {
  const canvas=byId("plot"), ctx=canvas.getContext("2d");
  if (!ctx) return;
  const w=canvas.clientWidth,h=canvas.clientHeight;
  if (!w || !h) return;
  const dpr=Math.min(window.devicePixelRatio||1,2);
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);
  const left=58, right=w-14, top=12, bottom=h-22;
  ctx.font="10px system-ui";ctx.textBaseline="middle";ctx.lineWidth=1;ctx.textAlign="right";
  let lo=Infinity,hi=-Infinity;
  const known=history.filter(p=>p.equity!==null);
  for(const p of known){lo=Math.min(lo,p.equity);hi=Math.max(hi,p.equity);}
  if (known.length) {const pad=Math.max(.01,(hi-lo)*.15,lo===hi?Math.abs(hi)*.001:0);lo-=pad;hi+=pad;}
  for(let i=0;i<4;i++) {
    const y=top+(bottom-top)*i/3;
    ctx.beginPath();ctx.strokeStyle="#d4ceaa2a";ctx.setLineDash([3,4]);ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();ctx.setLineDash([]);
    if (known.length){ctx.fillStyle="#bdbbb0";ctx.fillText(pt(hi-i*(hi-lo)/3,2),left-6,y);}
  }
  byId("plot-message").hidden=known.length>0;
  if (!known.length) {canvas.setAttribute("aria-label","Histórico patrimonial indisponível");return;}
  const first=history[0],last=history.at(-1),dur=last.time-first.time;
  const x=p=>dur?left+(p.time-first.time)*(right-left)/dur:(left+right)/2;
  const y=p=>bottom-(p.equity-lo)*(bottom-top)/(hi-lo);
  const segments=[];let segment=[];
  for(const point of history){
    if(point.equity===null){if(segment.length)segments.push(segment);segment=[];}
    else segment.push(point);
  }
  if(segment.length)segments.push(segment);
  const gradient=ctx.createLinearGradient(0,top,0,bottom);
  gradient.addColorStop(0,"#ffda3845");gradient.addColorStop(1,"#ffda3800");
  ctx.lineJoin="round";ctx.lineWidth=2;
  for(const points of segments){
    ctx.beginPath();points.forEach((p,i)=>i?ctx.lineTo(x(p),y(p)):ctx.moveTo(x(p),y(p)));
    ctx.strokeStyle="#ffda38";ctx.stroke();const end=points.at(-1);
    if(points.length>1){ctx.lineTo(x(end),bottom);ctx.lineTo(x(points[0]),bottom);ctx.closePath();ctx.fillStyle=gradient;ctx.fill();}
    ctx.beginPath();ctx.arc(x(end),y(end),2.8,0,Math.PI*2);ctx.fillStyle="#fff19c";ctx.fill();
  }
  ctx.fillStyle="#bdbbb0";ctx.textAlign=dur?"left":"center";ctx.fillText(localeTime(first.time),x(first),h-6);
  if(dur){ctx.textAlign="right";ctx.fillText(localeTime(last.time),right,h-6);}
  canvas.setAttribute("aria-label","Patrimônio paper de "+money(known[0].equity)+" USDT em "+localeTime(known[0].time)+" até "+money(known.at(-1).equity)+" USDT em "+localeTime(known.at(-1).time));
}
const zoneNames = {heatmap_estimated:"Heatmap estimado", pivot_proxy:"Pivôs de preço"};
function zoneName(source) {
  return zoneNames[source] || (source === "unavailable" ? "Indisponível" : "Sem fonte registrada");
}
function signalSource(row) {
  if (row.enrollment_bar) return "—";
  const receipts = Object.values(row.receipts || {});
  const features = receipts.map(r => r?.features).filter(Boolean);
  const source = row.zone_source || features.find(f => f.zone_source)?.zone_source;
  const required = row.required_zone_source || features.find(f => f.required_zone_source)?.required_zone_source;
  if (source === "unavailable" && zoneNames[required]) return zoneName(required) + " · indisponível";
  return zoneName(source);
}
function receipt(row, side) {
  if (row.enrollment_bar) return "Inscrita após o fechamento";
  const value = row.receipts?.[side];
  if(!value) return "—";
  const outcome=String(value.outcome??"").toUpperCase();
  const state=({PASS:"Liberado", FAIL:"Bloqueado", UNAVAILABLE:"Indisponível"})[outcome] || describe(outcome);
  return state+(Array.isArray(value.reasons)&&value.reasons.length?" · "+value.reasons.map(describe).join(", "):"");
}
const tabs={
  signals:{source:()=>data?.monitor?.observations,empty:"Nenhuma avaliação de sinal paper registrada.",fields:[["Contrato",r=>plain(r.symbol)],["Estratégia",r=>plain(r.strategy_id)],["Fonte da zona",signalSource],["Barra fechada",r=>localeTime(r.bar_end)],["Recibo",r=>r.entry_receipt_id?.slice(0,12) || "—"],["Long",r=>receipt(r,"long")],["Short",r=>receipt(r,"short")],["Lado do sinal",r=>describe(r.side)],["Observado em",r=>localeTime(r.time)]]},
  results:{source:()=>data?.factory?.results, empty:"Nenhuma avaliação de estratégia publicada pelo Factory.", fields:[["Contrato",r=>plain(r.symbol)],["Estratégia",r=>plain(r.strategy)],["Fonte da estratégia",r=>zoneName(r.zone_source)],["PF líquido",r=>pt(r.profit_factor,3)],["Drawdown",r=>pct(r.max_drawdown_pct)],["Trades",r=>pt(r.trades)],["Resultado",r=>describe(r.outcome)],["Motivo",r=>plain(Array.isArray(r.reasons)?r.reasons.map(describe).join(", "):r.reason??r.error)]]},
  positions:{source:()=>data?.monitor?.positions,empty:"Nenhuma posição paper aberta.",fields:[["Contrato",r=>plain(r.symbol)],["Lado",r=>describe(r.side)],["Fonte da entrada",r=>zoneName(r.zone_source)],["Quantidade",r=>price(r.qty)],["Entrada",r=>price(r.entry_price)],["Marcação",r=>price(r.mark_price)],["P&L (USDT)",r=>money(r.pnl)]]},
  trades:{source:()=>data?.monitor?.trades,empty:"Nenhuma operação paper encerrada.",fields:[["Contrato",r=>plain(r.symbol)],["Lado",r=>describe(r.side)],["Fonte da entrada",r=>zoneName(r.zone_source)],["Entrada",r=>price(r.entry_price)],["Saída",r=>price(r.exit_price)],["P&L (USDT)",r=>money(r.pnl)],["Fechamento",r=>localeTime(r.closed_at)]]}
};
tabs.approved={source:()=>data?.factory?.approved_summary,empty:"Nenhuma estratégia aprovada pelos critérios fora da amostra.",fields:tabs.results.fields};
function details(){
  const conf=tabs[activeTab], items=conf.source(), box=byId("records");
  box.replaceChildren();box.setAttribute("aria-labelledby","tab-"+activeTab);
  if(!Array.isArray(items) || !items.length){const p=document.createElement("p");p.className="empty-records";p.textContent=Array.isArray(items)?conf.empty:"Aguardando dados desta seção.";box.append(p);return;}
  const table=document.createElement("table");
  const row=table.createTHead().insertRow();
  conf.fields.forEach(([label])=>{const th=document.createElement("th");th.scope="col";th.textContent=label;row.append(th);});
  const body=table.createTBody();
  items.forEach(item=>{if(!item || typeof item!=="object") return;const r=body.insertRow();for(const [,fn] of conf.fields)r.insertCell().textContent=fn(item);});
  box.append(table);
}
function render(){
  const f=data?.factory??{},m=data?.monitor??{};
  const p=f.profile;
  write("pf-limit", p ? "> "+pt(p.profit_factor_strictly_above,2) : "—");
  write("dd-limit", p ? "≤ "+pt(p.max_drawdown_pct)+"%" : "—");
  const sources = p?.entry_rule_parameters?.zone_sources;
  byId("zone-sources").hidden = !sources;
  if (sources?.all === "pivot_proxy") {
    write("zone-sources", "Todos os contratos usam pivôs confirmados de preço (LAST) para o Liquidity Sweep.");
  } else if (sources?.heatmap_estimated) {
    const mapped = sources.heatmap_estimated.join(", ");
    write("zone-sources", "Heatmap estimado (MARK) em " + mapped + ". Pivôs de preço (LAST) nos demais contratos.");
  }
  const captures = sources?.heatmap_estimated && Array.isArray(m.heatmaps) ? m.heatmaps : [];
  byId("heatmap-captures").hidden = captures.length === 0;
  write("heatmap-captures", captures.length ? "Coleta paper · " + captures.map(book => {
    const info = book.status === "valid" ? pt(book.cluster_count) + " zonas" : describe(book.reason || book.status);
    return book.symbol + " · " + info;
  }).join(" | ") : "");
  write("campaign-config", p ?
    `Factory com ${pt(f.workers)} processos de pesquisa. ${p.entry_rule_description || "Regra de entrada registrada no Factory."} Saídas após ${p.holdings_bars.join(" ou ")} barras. OOS de ${new Date(p.oos_start).toLocaleDateString("pt-BR",{timeZone:"UTC"})} a ${new Date(Date.parse(p.oos_end_exclusive)-1).toLocaleDateString("pt-BR",{timeZone:"UTC"})} (UTC). Referência por entrada de ${pt(p.fixed_quote_usdt)} USDT. Taxa de ${pt(p.fee_bps,1)} bps e slippage de ${pt(p.slippage_bps)} bps por execução, mais funding.` :
    "Aguardando configuração do Factory.");
  const done=num(f.processed),total=num(f.universe_total);
  const pending=total===null||done===null?null:Math.max(0,total-done);
  write("processed",pt(done));write("universe",pt(total));write("done",pt(done));write("pending",pt(pending));
  const coverage=total>0 && done!==null?done*100/total:null;
  byId("progress").style.width=Math.max(0,Math.min(100,coverage||0))+"%";
  write("factory-meta",coverage===null?"Aguardando o Factory":pt(coverage,1)+"% do universo");
  write("current-symbol",plain(f.current_symbol));write("factory-state",describe(f.status));
  write("approved",pt(f.approved_count));write("tested",pt(f.candidates_tested));write("monitor-state",(m.service_state==="active" ? "Monitor ativo · " : "")+describe(m.status));
  const e=num(m.equity), initial=num(m.initial_capital), ret=e!==null&&initial>0?(e/initial-1)*100:null;
  write("equity",money(e));write("return",ret===null?"—":(ret>0?"+":"")+pct(ret));
  byId("return").className=ret>0?"positive":ret<0?"negative":"";
  write("return-context",initial===null?"":" sobre "+pt(initial)+" USDT");
  history=(Array.isArray(m.equity_history)?m.equity_history:[]).map(p=>({time:stamp(p?.time),equity:num(p?.equity)})).filter(p=>p.time!==null).sort((a,b)=>a.time-b.time);
  write("history-count",history.length?pt(history.length)+(history.length===1?" registro":" registros"):"Sem registros");
  const failed=num(f.failed), factoryErrors=byId("factory-errors");
  factoryErrors.hidden=!(failed>0);
  if(failed>0)factoryErrors.textContent=pt(failed)+(failed===1?" contrato com erro de processamento":" contratos com erro de processamento");
  const errors=Array.isArray(m.errors)?m.errors:[], monitorErrors=byId("monitor-errors");
  monitorErrors.hidden=errors.length===0;
  if(errors.length){const first=errors[0];monitorErrors.textContent="Monitor · "+(typeof first==="string"?first:plain(first?.message??first?.error))+(errors.length>1?" (+"+(errors.length-1)+")":"");}
  drawBubbles(done,pending);plot();details();
}
function setTab(tab) {
  activeTab=tab;
  document.querySelectorAll("[data-tab]").forEach(button=>{const selected=button.dataset.tab===activeTab;button.setAttribute("aria-selected",String(selected));button.tabIndex=selected?0:-1;});
  details();
}
const buttons=Array.from(document.querySelectorAll("[data-tab]"));
buttons.forEach((btn,i)=>{
  btn.addEventListener("click",()=>setTab(btn.dataset.tab));
  btn.addEventListener("keydown",e=>{
    const index={ArrowRight:(i+1)%buttons.length,ArrowLeft:(i+buttons.length-1)%buttons.length,Home:0,End:buttons.length-1}[e.key];
    if(index!==undefined){e.preventDefault();buttons[index].focus();setTab(buttons[index].dataset.tab);}
  });
});
async function refresh() {
  if(request) return;
  request=new AbortController();const timer=setTimeout(()=>request?.abort(),12000);
  const button=byId("refresh");button.disabled=true;
  try {
    const res=await fetch("/api/status",{cache:"no-store",signal:request.signal});
    if (!res.ok) throw new Error(String(res.status));
    const incoming=await res.json();
    if(!incoming || (!incoming.factory && !incoming.monitor)) throw new Error("invalid status");
    data=incoming;render();latestSuccess=Date.now();
    byId("alert").hidden=true;byId("feed-dot").className="connected";write("feed-label","Painel conectado");
    write("sync-time","Sincronizado "+new Date(latestSuccess).toLocaleTimeString("pt-BR"));
  }catch{
    byId("feed-dot").className="offline";write("feed-label","Conexão indisponível");
    const alert=byId("alert");alert.textContent=latestSuccess?"Exibindo a última leitura recebida. Reconectando ao serviço local.":"Aguardando conexão com o serviço local. A atualização será repetida automaticamente.";alert.hidden=false;
  }finally{clearTimeout(timer);request=null;button.disabled=false;}
}
new ResizeObserver(()=>{const d=num(data?.factory?.processed), t=num(data?.factory?.universe_total);drawBubbles(d,d===null||t===null?null:Math.max(0,t-d));plot();}).observe(document.querySelector(".board"));
byId("refresh").addEventListener("click",refresh);
document.addEventListener("visibilitychange",()=>{if(!document.hidden) refresh();});
render();refresh();setInterval(()=>{if(!document.hidden)refresh();},5000);
