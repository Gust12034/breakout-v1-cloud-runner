#!/usr/bin/env node
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class FakeRange {
  constructor(sheet, row, column, numRows, numColumns) {
    this.sheet = sheet;
    this.row = row;
    this.column = column;
    this.numRows = numRows;
    this.numColumns = numColumns;
  }
  getValues() {
    this.sheet.readCalls += 1;
    const result = [];
    for (let r = 0; r < this.numRows; r += 1) {
      const source = this.sheet.rows[this.row - 1 + r] || [];
      const row = [];
      for (let c = 0; c < this.numColumns; c += 1) {
        const value = source[this.column - 1 + c];
        row.push(value === undefined ? '' : value);
      }
      result.push(row);
    }
    return result;
  }
  setValues(values) {
    if (!Array.isArray(values) || values.length !== this.numRows) {
      throw new Error('FakeRange setValues row count mismatch');
    }
    values.forEach((source, r) => {
      if (!Array.isArray(source) || source.length !== this.numColumns) {
        throw new Error('FakeRange setValues column count mismatch');
      }
      const index = this.row - 1 + r;
      while (this.sheet.rows.length <= index) this.sheet.rows.push([]);
      for (let c = 0; c < this.numColumns; c += 1) {
        this.sheet.rows[index][this.column - 1 + c] = source[c];
      }
    });
    this.sheet.writeCalls += 1;
    return this;
  }
  setFontWeight() { return this; }
}

class FakeSheet {
  constructor(name) {
    this.name = name;
    this.rows = [];
    this.readCalls = 0;
    this.writeCalls = 0;
  }
  getLastRow() { return this.rows.length; }
  getRange(row, column, numRows, numColumns) {
    return new FakeRange(this, row, column, numRows, numColumns);
  }
  getDataRange() {
    const columns = Math.max(1, ...this.rows.map(row => row.length));
    return this.getRange(1, 1, Math.max(1, this.rows.length), columns);
  }
  appendRow(row) {
    this.rows.push(row.slice());
    this.writeCalls += 1;
    return this;
  }
  deleteRow(rowNumber) {
    this.rows.splice(rowNumber - 1, 1);
    this.writeCalls += 1;
  }
  setFrozenRows() {}
}

class FakeSpreadsheet {
  constructor() { this.sheets = new Map(); }
  getSheetByName(name) { return this.sheets.get(name) || null; }
  insertSheet(name) {
    const sheet = new FakeSheet(name);
    this.sheets.set(name, sheet);
    return sheet;
  }
  toast() {}
}

function makeContext() {
  const spreadsheet = new FakeSpreadsheet();
  const properties = new Map([
    ['SPREADSHEET_ID', 'test-sheet-id'],
    ['TELEGRAM_BOT_TOKEN', 'test-telegram-token'],
    ['TELEGRAM_CHAT_ID', '123456']
  ]);
  const telegramRequests = [];
  let telegramShouldFail = false;
  let uuid = 0;
  const context = {
    console: {
      log() {},
      warn() {},
      error() {}
    },
    SpreadsheetApp: {
      openById(id) {
        assert.equal(id, 'test-sheet-id');
        return spreadsheet;
      },
      getActiveSpreadsheet() { return spreadsheet; }
    },
    PropertiesService: {
      getScriptProperties() {
        return {
          getProperty(key) { return properties.has(key) ? properties.get(key) : null; },
          setProperty(key, value) { properties.set(key, String(value)); },
          deleteProperty(key) { properties.delete(key); }
        };
      }
    },
    LockService: {
      getScriptLock() {
        return { waitLock() {}, tryLock() { return true; }, releaseLock() {} };
      }
    },
    ContentService: {
      MimeType: { JSON: 'application/json' },
      createTextOutput(content) {
        return {
          content: String(content),
          setMimeType() { return this; }
        };
      }
    },
    HtmlService: {
      createHtmlOutput(content) { return { content: String(content) }; }
    },
    Utilities: {
      getUuid() { uuid += 1; return 'uuid-' + uuid; },
      formatDate(date) { return date.toISOString(); }
    },
    UrlFetchApp: {
      fetch(url, options) {
        telegramRequests.push({ url, options });
        return {
          getResponseCode() { return telegramShouldFail ? 500 : 200; },
          getContentText() {
            return telegramShouldFail
              ? '{"ok":false,"description":"simulated delivery failure"}'
              : '{"ok":true,"result":{"message_id":1}}';
          }
        };
      }
    },
    ScriptApp: {
      getProjectTriggers() { return []; }
    },
    Date,
    JSON,
    Math,
    Object,
    Array,
    String,
    Number,
    RegExp,
    Error,
    Map,
    Set
  };
  vm.createContext(context);
  return {
    context,
    spreadsheet,
    telegramRequests,
    properties,
    setTelegramFailure(value) { telegramShouldFail = Boolean(value); }
  };
}

const sourcePath = path.join(__dirname, '..', 'google-apps-script', 'Code.gs');
const source = fs.readFileSync(sourcePath, 'utf8');
const { context, spreadsheet, telegramRequests, setTelegramFailure } = makeContext();
vm.runInContext(source, context, { filename: 'Code.gs' });

const notification = context.buildReportNotification_([
  { kind: 'runner_booting', message: 'BOOT' },
  { kind: 'run_start', message: 'START' }
]);
assert.ok(notification.includes('\nSTART'), 'startup notification should contain a real newline');
assert.ok(!notification.includes('\\nSTART'), 'startup notification must not contain literal backslash-n');
assert.ok(!notification.includes('وضعیت نهایی اجرا تأیید نشده'), 'startup notification must not falsely claim that the run failed to finish');

const noSignalSnapshot = {
  run_finished_at: '2026-12-26 12:00:00 UTC',
  paper_trading_enabled: true, paused: false, new_entries_allowed: true,
  entry_diagnostics: {
    raw_signal_count: 0, paper_eligible_signal_count: 0, blocked_signals_count: 0,
    calm_market_blocked_signals_count: 0, new_entries_this_run: 0,
    max_new_entries_per_run: 4, entry_limit_reached: false,
    entry_path_counts: {calm_market_block:0, already_processed_bar:0, stale_signal:0,
      next_candle_missing:0, candle_gap:0, gap_invalidated:0, minimum_qty:0,
      existing_position:0, opened:0}
  },
  market_scan: { requested_count: 100, analyzed_count: 100, error_count: 0 },
  calm_market_filter: { enabled: true, ready: true, allowed: false, reason: 'BTC_daily_ADX_at_or_above_threshold' }
};
const noSignalMessage = context.buildReportNotification_([
  { kind: 'calm_market_filter_blocked', message: 'MISLEADING CALM BLOCK' },
  { kind: 'top_coins_market_scan', message: 'SCAN COMPLETE' },
  { kind: 'run_end', message: 'RUN END' }
], noSignalSnapshot);
assert.ok(!noSignalMessage.includes('MISLEADING CALM BLOCK'), 'do not claim Calm blocked entries when no actual signal was blocked');
assert.ok(noSignalMessage.includes('سیگنال خام مطابق Pine: 0'), 'report must expose the raw Pine signal count');
assert.ok(noSignalMessage.includes('هیچ سیگنال خامی'), 'report must explain a zero-signal run');
assert.ok(noSignalMessage.includes('مسدود'), 'report must show the active Calm gate state');
assert.ok(noSignalMessage.includes('جزئیات مسیر ورود'), 'report must show the entry-path diagnostic summary');

const blockedSignalSnapshot = {
  ...noSignalSnapshot,
  new_entries_allowed: false,
  entry_diagnostics: {
    raw_signal_count: 2, paper_eligible_signal_count: 2, blocked_signals_count: 2,
    calm_market_blocked_signals_count: 2, new_entries_this_run: 0
  },
  calm_market_filter: { enabled: true, ready: true, allowed: false, reason: 'BTC_daily_ADX_at_or_above_threshold' }
};
const blockedSignalMessage = context.buildReportNotification_([
  { kind: 'calm_market_filter_blocked', message: 'REAL CALM BLOCK' },
  { kind: 'run_end', message: 'RUN END' }
], blockedSignalSnapshot);
assert.ok(blockedSignalMessage.includes('REAL CALM BLOCK'), 'show Calm block when actual strategy signals were blocked');
assert.ok(blockedSignalMessage.includes('مسدودشده توسط Calm: 2'), 'report must quantify actual Calm-blocked signals');

const initialNotificationPreferences = context.getNotificationPreferences_();
assert.deepEqual(
  Object.keys(initialNotificationPreferences).sort(),
  ['critical', 'execution', 'lifecycle', 'market', 'summary', 'trades'].sort()
);
assert.ok(Object.values(initialNotificationPreferences).every(value => value === true));

const marketOffReply = context.executeTelegramCommand_('/notify market off');
assert.ok(marketOffReply.includes('تنظیم اعلان‌ها ذخیره شد'));
assert.equal(context.getNotificationPreferences_().market, false);
const preferenceFilteredMessage = context.buildReportNotification_([
  { kind: 'top_coins_market_scan', message: 'MARKET SHOULD BE HIDDEN' },
  { kind: 'position_open', message: 'TRADE SHOULD BE SHOWN' },
  { kind: 'fatal_error', message: 'CRITICAL SHOULD BE SHOWN' }
]);
assert.ok(!preferenceFilteredMessage.includes('MARKET SHOULD BE HIDDEN'));
assert.ok(preferenceFilteredMessage.includes('TRADE SHOULD BE SHOWN'));
assert.ok(preferenceFilteredMessage.includes('CRITICAL SHOULD BE SHOWN'));
context.executeTelegramCommand_('/notify market on');
assert.equal(context.getNotificationPreferences_().market, true);

context.executeTelegramCommand_('/notify all off');
assert.ok(Object.values(context.getNotificationPreferences_()).every(value => value === false));
assert.equal(
  context.buildReportNotification_([{ kind: 'fatal_error', message: 'HIDDEN AFTER ALL OFF' }]),
  '',
  'all-off must suppress Telegram report delivery while event persistence remains independent'
);
context.executeTelegramCommand_('/notify all on');
assert.ok(Object.values(context.getNotificationPreferences_()).every(value => value === true));
assert.ok(context.executeTelegramCommand_('/notifications').includes('/notify critical off'));

const events = [];
for (let i = 0; i < 125; i += 1) {
  events.push({ kind: 'warmup', message: 'warmup-' + i, payload: { symbol: 'COIN' + i } });
}
events.push({
  kind: 'position_open',
  message: 'position opened',
  payload: {
    position_id: 'position-test-1', symbol: 'BTCUSDT', side: 'Buy',
    qty: 0.01, entry_price: 50000, initial_stop: 49000,
    current_stop: 49000, target: 52000, tp_active: true, opened_at_ms: 1000
  }
});
events.push({
  kind: 'position_update',
  message: 'position stop updated',
  payload: { position_id: 'position-test-1', current_stop: 50500, target: 52000 }
});
events.push({
  kind: 'position_closed',
  message: 'position closed',
  payload: {
    position_id: 'position-test-1', qty: 0.01, entry_price: 50000,
    exit_price: 51000, closed_at_ms: 2000, last_stop: 50500,
    target: 52000, net_pnl_model: 9.5, exchange_closed_pnl: 9.4, exit_reason: 'test'
  }
});
events.push({
  kind: 'top_coins_market_scan',
  message: 'market scan complete: 100/100',
  payload: { oversized_detail: 'x'.repeat(60000) }
});
events.push({
  kind: 'run_end',
  message: 'RUN FINISHED SUCCESSFULLY',
  payload: { status: 'success' }
});

const reportSnapshot = {
  run_status: 'success',
  run_mode: 'four_hour_analysis_and_paper_execution',
  mode: 'PAPER_SIMULATION',
  signal_data_source: 'binance_spot_public_ohlcv',
  paper_trading_enabled: true,
  effective_paper_trading_enabled: true,
  paper_slippage_bps: 10,
  paper_account: { initial_capital: 10000, cash_balance: 9999, equity: 10005, realized_pnl: -1, unrealized_pnl: 6, fees_paid: 1, open_positions: 1, closed_trades: 2, wins: 1, losses: 1 },
  entry_diagnostics: { raw_signal_count: 3, paper_eligible_signal_count: 1, blocked_signals_count: 2, new_entries_this_run: 1 },
  paper_positions: ['BTCUSDT'],
  calm_market_filter: {
    enabled: true, ready: true, allowed: true, reason: 'passed',
    btc_daily_adx: 21.4, btc_abs_30d_return_pct: 4.2,
    adx_max_exclusive: 25.0, max_abs_30d_return_pct: 10.0
  },
  run_started_at: '2026-11-26 10:00:00 UTC',
  run_finished_at: '2026-11-26 10:00:45 UTC',
  analyze_top_coins: true,
  trading_enabled: false,
  bot_trading_enabled_configured: false,
  portfolio_limits: {
    max_open_positions: 7,
    max_new_entries_per_run: 4,
    risk_per_position_pct: 6.5,
    portfolio_max_notional_x: 9,
    portfolio_margin_budget_pct: 100,
    max_exchange_leverage_cap: 10
  },
  market_scan: { requested_count: 100, analyzed_count: 100, error_count: 0, complete: true }
};
const response = context.handleReport_({
  events,
  strategy_state: { symbols: {} },
  snapshot: reportSnapshot
});
const responseData = JSON.parse(response.content);
assert.equal(responseData.ok, true);
assert.equal(responseData.events_received, events.length);
assert.equal(responseData.events_saved, events.length, 'all events above 100 must be persisted');
assert.equal(responseData.run_end_events_saved, 1, 'run_end must be counted and persisted');
assert.equal(responseData.notification_status, 'sent');
assert.equal(responseData.delivery_metadata_saved, true);
assert.equal(telegramRequests.length, 1, 'one compact report should cause one Telegram request');

const eventsSheet = spreadsheet.getSheetByName('Events');
assert.equal(eventsSheet.getLastRow() - 1, events.length);
const storedKinds = eventsSheet.rows.slice(1).map(row => row[2]);
assert.equal(storedKinds[storedKinds.length - 1], 'run_end', 'the final run_end event must not be truncated');
const largePayloadRow = eventsSheet.rows.find(row => row[2] === 'top_coins_market_scan');
const compactPayload = JSON.parse(largePayloadRow[4]);
assert.equal(compactPayload._truncated, true, 'oversized event payload should be compacted');
assert.ok(largePayloadRow[4].length <= 40000, 'event cell must remain below the safe cell limit');

const positionsSheet = spreadsheet.getSheetByName('Positions');
assert.equal(positionsSheet.getLastRow(), 2, 'one position record should be persisted');
assert.equal(positionsSheet.rows[1][0], 'position-test-1');
assert.equal(positionsSheet.rows[1][3], 'CLOSED', 'open/update/close events must be applied in order');
assert.equal(Number(positionsSheet.rows[1][11]), 51000);

const storedState = context.getBotState_();
assert.equal(storedState.snapshot.report_delivery.events_saved, events.length);
assert.equal(storedState.snapshot.report_delivery.notification_status, 'sent');

// Existing-position updates should read the Positions tab once for headers and once
// for the affected rows, not rescan the full sheet for every event.
const positionReadCallsBefore = positionsSheet.readCalls;
const positionWriteCallsBefore = positionsSheet.writeCalls;
setTelegramFailure(true);
const updateResponse = context.handleReport_({
  events: [
    {
      kind: 'position_update',
      message: 'position stop updated again',
      payload: { position_id: 'position-test-1', current_stop: 50700, target: 52000 }
    },
    { kind: 'run_end', message: 'RUN FINISHED SUCCESSFULLY', payload: { status: 'success' } }
  ],
  strategy_state: { symbols: {} },
  snapshot: reportSnapshot
});
const updateData = JSON.parse(updateResponse.content);
assert.equal(positionsSheet.readCalls - positionReadCallsBefore, 2, 'batch position update should perform bounded reads');
assert.equal(positionsSheet.writeCalls - positionWriteCallsBefore, 1, 'existing position changes should be written in one batch');
assert.equal(Number(positionsSheet.rows[1][7]), 50700, 'the existing position stop should update');
assert.equal(updateData.notification_status, 'failed', 'Telegram API failure must be surfaced in report telemetry');
assert.equal(updateData.notification_errors, 1);
assert.equal(context.getBotState_().snapshot.report_delivery.notification_status, 'failed');

const botSnapshotBeforeMonitor = context.getBotState_().bot_snapshot;
assert.equal(botSnapshotBeforeMonitor.trading_enabled, false, 'last Bot snapshot should be stored separately');

setTelegramFailure(false);
const monitorSnapshot = {
  run_status: 'success',
  run_mode: 'position_monitor',
  paper_slippage_bps: 10,
  run_started_at: '2026-11-26 10:05:00 UTC',
  run_finished_at: '2026-11-26 10:05:08 UTC',
  trading_enabled: false,
  effective_trading_enabled: false,
  bot_trading_enabled_configured: true,
  analysis_performed: false,
  mode: 'PAPER_SIMULATION',
  paper_trading_enabled: true,
  effective_paper_trading_enabled: false,
  paper_account: { initial_capital: 10000, cash_balance: 9999, equity: 10005, realized_pnl: -1, unrealized_pnl: 6, fees_paid: 1, open_positions: 1, closed_trades: 2, wins: 1, losses: 1 },
  portfolio_limits: {
    max_open_positions: 7,
    max_new_entries_per_run: 4,
    risk_per_position_pct: 6.5,
    portfolio_max_notional_x: 9.0
  }
};
const monitorResponse = context.handleReport_({
  events: [
    { kind: 'position_monitor_summary', message: 'monitor completed', payload: {} },
    { kind: 'run_end', message: 'MONITOR FINISHED', payload: { status: 'success' } }
  ],
  strategy_state: { symbols: {} },
  snapshot: monitorSnapshot
});
assert.equal(JSON.parse(monitorResponse.content).ok, true);
const stateAfterMonitor = context.getBotState_();
assert.equal(stateAfterMonitor.snapshot.run_mode, 'position_monitor');
assert.equal(stateAfterMonitor.monitor_snapshot.trading_enabled, false);
assert.equal(stateAfterMonitor.monitor_snapshot.bot_trading_enabled_configured, true);
assert.equal(stateAfterMonitor.bot_snapshot.trading_enabled, false, 'monitor must not overwrite the last Bot trading flag');
assert.equal(stateAfterMonitor.monitor_snapshot.report_delivery.notification_status, 'sent');

const statusText = context.buildStatusMessage_(stateAfterMonitor);
assert.ok(statusText.includes('PAPER SIMULATION (بدون سفارش‌گذاری صرافی)'));
assert.ok(statusText.includes('مدیریت دستی پوزیشن‌های ذخیره‌شده'));
assert.ok(statusText.includes('Equity مدل: 10,005 USDT'));
assert.ok(statusText.includes('PnL شناور: 6 USDT'));
assert.ok(statusText.includes('سیگنال خام: 3'));
assert.ok(statusText.includes('حداکثر پوزیشن هم‌زمان: 7'));
assert.ok(statusText.includes('حداکثر ورودی در هر اجرا: 4'));
assert.ok(statusText.includes('لغزش فرضی ورود/خروج: 10 bps'));
assert.ok(statusText.includes('فیلتر Calm Market: ✅ شرایط ورود تأیید شد'));
assert.ok(statusText.includes('BTC Daily ADX: 21.4'));
assert.ok(statusText.includes('قدر مطلق بازده ۳۰روزه BTC: 4.2%'));
assert.ok(!statusText.includes('Bitget'));
assert.ok(!statusText.includes('Demo'));

const telegramCountBeforeSuppressedReport = telegramRequests.length;
const eventRowsBeforeSuppressedReport = eventsSheet.getLastRow();
context.executeTelegramCommand_('/notify all off');
const suppressedResponse = context.handleReport_({
  events: [
    { kind: 'fatal_error', message: 'Persist this alert without Telegram delivery', payload: { code: 'test' } },
    { kind: 'run_end', message: 'RUN FINISHED', payload: { status: 'success' } }
  ],
  strategy_state: { symbols: {} },
  snapshot: {
    run_status: 'success',
    run_mode: 'four_hour_analysis_and_paper_execution',
    run_started_at: '2026-11-26 10:10:00 UTC',
    run_finished_at: '2026-11-26 10:10:05 UTC',
    trading_enabled: false,
    bot_trading_enabled_configured: false
  }
});
const suppressedData = JSON.parse(suppressedResponse.content);
assert.equal(suppressedData.notification_status, 'skipped');
assert.equal(suppressedData.notifications_attempted, 0);
assert.equal(suppressedData.events_saved, 2);
assert.equal(eventsSheet.getLastRow() - eventRowsBeforeSuppressedReport, 2, 'notification preferences must never suppress event persistence');
assert.equal(telegramRequests.length, telegramCountBeforeSuppressedReport, 'all-off must not call Telegram');
context.executeTelegramCommand_('/notify all on');

// Final snapshots must carry run_end even when an older runner omitted the event.
// A retry with the same request_id must not append duplicate rows or resend Telegram.
const idempotentBody = {
  request_id: 'paper-report-test-0001',
  events: [{ kind: 'paper_portfolio_summary', message: 'fallback lifecycle test', payload: {} }],
  strategy_state: { symbols: {} },
  snapshot: {
    run_status: 'success',
    run_mode: 'four_hour_analysis_and_paper_execution',
    run_started_at: '2026-11-26 11:10:00 UTC',
    run_finished_at: '2026-11-26 11:10:05 UTC',
    trading_enabled: false,
    bot_trading_enabled_configured: false
  }
};
const fallbackResponse = JSON.parse(context.handleReport_(idempotentBody).content);
assert.equal(fallbackResponse.run_end_events_received, 1, 'server must add a missing final lifecycle event');
assert.equal(fallbackResponse.run_end_events_saved, 1, 'server must persist its repaired run_end');
assert.equal(fallbackResponse.request_id, idempotentBody.request_id);
const rowsAfterFirstIdempotentReport = eventsSheet.getLastRow();
const duplicateResponse = JSON.parse(context.handleReport_(idempotentBody).content);
assert.equal(duplicateResponse.duplicate, true, 'completed request IDs must return a duplicate acknowledgement');
assert.equal(eventsSheet.getLastRow(), rowsAfterFirstIdempotentReport, 'a retried report must not append duplicate events');

// A concurrent copy of a report already being processed must ask the client to retry.
const inProgressId = 'paper-report-in-progress-0001';
assert.equal(context.claimReportRequest_(inProgressId), 'claimed');
const inProgressResponse = JSON.parse(context.handleReport_({
  request_id: inProgressId, events: [], strategy_state: {}, snapshot: {}
}).content);
assert.equal(inProgressResponse.retryable, true);
assert.equal(inProgressResponse.error, 'report_in_progress');
context.finishReportRequest_(inProgressId, false);

// Simulate a prior attempt that appended its first row and then failed.
// The retry must append only the missing event rows while reporting the full receipt count.
const partialId = 'paper-report-partial-0001';
eventsSheet.appendRow([partialId + ':0', '2026-12-09T12:00:00Z', 'warmup', 'already persisted row', '{}']);
const beforePartialRetry = eventsSheet.getLastRow();
const partialBody = {
  request_id: partialId,
  events: [
    { kind: 'warmup', message: 'already persisted row', payload: {} },
    { kind: 'paper_portfolio_summary', message: 'missing row', payload: {} }
  ],
  strategy_state: { symbols: {} },
  snapshot: { run_status: 'success', run_mode: 'four_hour_analysis_and_paper_execution' }
};
const partialRetry = JSON.parse(context.handleReport_(partialBody).content);
assert.equal(eventsSheet.getLastRow() - beforePartialRetry, 1, 'partial retry should append only the missing row');
assert.equal(partialRetry.events_received, 2);
assert.equal(partialRetry.events_saved, 2, 'telemetry should count the entire logical report');
assert.equal(partialRetry.events_appended, 1);
assert.equal(partialRetry.events_deduplicated, 1);
assert.equal(partialRetry.idempotency_protocol, 'request_id-v1');

// Batched BotState updates should use one sheet write for multiple related keys.
const stateSheet = spreadsheet.getSheetByName('BotState');
const stateWritesBefore = stateSheet.writeCalls;
context.setStateValuesBatch_({ 'batch-test-a': 'A', 'batch-test-b': 'B' });
assert.equal(stateSheet.writeCalls - stateWritesBefore, 1, 'BotState batch updates must be a single write');

const startupTelegramCount = telegramRequests.length;
context.handleReport_({
  request_id: 'paper-startup-report-0001',
  events: [{ kind: 'run_start', message: 'startup only' }],
  strategy_state: {},
  snapshot: { run_started_at: '2026-11-26 12:00:00 UTC' }
});
assert.equal(telegramRequests.length, startupTelegramCount, 'startup acknowledgement should not block report persistence on Telegram');

const beforeOverflow = eventsSheet.getLastRow();
assert.throws(
  () => context.handleReport_({
    events: new Array(2001).fill({ kind: 'warmup', message: 'overflow', payload: {} }),
    strategy_state: {},
    snapshot: reportSnapshot
  }),
  /supported maximum/,
  'over-limit report should fail explicitly instead of silently discarding events'
);
assert.equal(eventsSheet.getLastRow(), beforeOverflow, 'rejected report must not append partial rows');

context.setStateValue_('preserve-old-value', 'previous-good-value');
assert.throws(
  () => context.setStateValue_('preserve-old-value', 'x'.repeat(35000 * 101)),
  /100-chunk limit/,
  'oversized BotState values should fail before deleting the previous value'
);
assert.equal(context.getStateValues_()['preserve-old-value'], 'previous-good-value');

console.log('PASS: real newline formatting and startup notifications');
console.log('PASS: complete event persistence beyond 100 items and run_end retention');
console.log('PASS: event-cell compaction below the safe Sheets cell limit');
console.log('PASS: batched position lifecycle update (open -> update -> closed)');
console.log('PASS: existing position updates use bounded sheet reads and one write');
console.log('PASS: Telegram delivery failure is recorded for the final workflow verifier');
console.log('PASS: report-delivery telemetry is stored in BotState snapshot');
console.log('PASS: Telegram notifications can be toggled by group and preference state persists');
console.log('PASS: Telegram all-off skips delivery but still persists report events');
console.log('PASS: Position Monitor cannot overwrite the last Bot order-entry status');
console.log('PASS: /status distinguishes GitHub Bot setting from the last Bot execution');
console.log('PASS: /status reports effective configurable portfolio limits');
console.log('PASS: oversized event batches fail closed without partial append');
console.log('PASS: oversized state values preserve the previous good value');
console.log('PASS: server repairs a missing run_end on completed reports');
console.log('PASS: report request IDs deduplicate retries and reject concurrent duplicates');
console.log('PASS: BotState related values are persisted in a single batch write');
console.log('PASS: startup report persistence does not wait on Telegram delivery');
console.log('PASS: partial event-batch retries append only missing deterministic event IDs');
