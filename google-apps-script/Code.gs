/** Breakout V1 Dynamic control plane for Google Apps Script + Google Sheets.
 * Keeps trade logic in Python. Stores reports/snapshots and handles Telegram commands.
 * Do not place secrets directly in this source file.
 */
const APP_NAME = 'Breakout V1 Dynamic';
const QUIET_EVENT_KINDS = { position_snapshot: true, warmup: true };
const TELEGRAM_NOTIFICATION_PREFS_KEY = 'TELEGRAM_NOTIFICATION_PREFERENCES_JSON';
const NOTIFICATION_GROUPS = {
  critical: {
    label: 'هشدارهای خطا و ایمنی',
    kinds: [
      'fatal_error', 'entry_execution_uncertain', 'top_coins_scan_failed',
      'demo_execution_universe_unavailable', 'demo_execution_universe_empty',
      'symbol_error', 'portfolio_risk_unknown', 'pending_order_preflight_failed',
      'entry_protection_failed', 'order_unconfirmed', 'entry_gap_immediate_close',
      'recovery_flattened_unprotected', 'position_monitor_error', 'market_data_gap'
    ]
  },
  trades: {
    label: 'بازشدن، بازیابی و بسته‌شدن پوزیشن',
    kinds: ['position_open', 'position_recovered', 'position_closed']
  },
  market: {
    label: 'گزارش تحلیل بازار و فیلتر بازار آرام',
    kinds: ['top_coins_market_scan', 'calm_market_filter_passed', 'calm_market_filter_blocked']
  },
  execution: {
    label: 'سیگنال‌ها و دلایل رد/توقف ورود',
    kinds: [
      'signal_dry_run', 'portfolio_entry_blocked', 'order_skipped_min_qty',
      'order_skipped_dynamic_leverage', 'order_skipped_invalid_portfolio_equity',
      'entry_decision_summary', 'entry_gap_invalidated', 'stale_signal_window', 'entry_blocked_calm_market'
    ]
  },
  summary: {
    label: 'خلاصه عملکرد Bot و پایش پوزیشن',
    kinds: ['portfolio_run_summary', 'position_monitor_summary', 'paper_portfolio_summary']
  },
  lifecycle: {
    label: 'شروع و پایان اجرا',
    kinds: ['run_start', 'runner_booting', 'run_end']
  }
};
const MAX_REPORT_EVENTS = 2000;
const REPORT_EVENT_BATCH_SIZE = 250;
const MAX_CELL_JSON_CHARS = 40000;
const STATE_HEADERS = ['key', 'value', 'updated_at'];
const EVENT_HEADERS = ['id', 'created_at', 'kind', 'message', 'payload_json'];
const POSITION_HEADERS = [
  'position_id', 'symbol', 'side', 'status', 'qty', 'entry_price', 'initial_stop',
  'current_stop', 'target', 'opened_at_ms', 'closed_at_ms', 'exit_price',
  'net_pnl_model', 'exchange_closed_pnl', 'exit_reason', 'data_json', 'created_at', 'updated_at'
];

function doGet(e) {
  const action = (e && e.parameter && e.parameter.action) || '';
  if (action === 'health') return jsonOutput_({ ok: true, app: APP_NAME, mode: 'google-apps-script' });
  return jsonOutput_({ ok: false, error: 'not_found', hint: 'Use action=health for a health check.' });
}

function doPost(e) {
  try {
    const params = (e && e.parameter) || {};
    if (params.route === 'telegram') return handleTelegramWebhook_(e, params);

    let body = {};
    try {
      body = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    } catch (_) {
      return jsonOutput_({ ok: false, error: 'invalid_json' });
    }
    if (!isAuthorized_(body.key)) return jsonOutput_({ ok: false, error: 'unauthorized' });
    if (body.action === 'state') return jsonOutput_({ ok: true, ...getBotState_() });
    if (body.action === 'report') return handleReport_(body);
    return jsonOutput_({ ok: false, error: 'unknown_action' });
  } catch (err) {
    console.error(err && err.stack ? err.stack : err);
    return jsonOutput_({ ok: false, error: String(err && err.message ? err.message : err).slice(0, 500) });
  }
}

/**
 * Run once from the Apps Script editor opened through the intended Google Sheet.
 * Safe to run again: existing bot state and snapshots are preserved.
 */
function initializeDatabase() {
  const active = SpreadsheetApp.getActiveSpreadsheet();
  if (!active) {
    throw new Error(
      'No bound spreadsheet found. Open the intended Google Sheet, then Extensions > Apps Script, and run initializeDatabase from that project.'
    );
  }

  // Web-app executions cannot reliably infer the parent spreadsheet, so persist its ID here.
  scriptProps_().setProperty('SPREADSHEET_ID', active.getId());
  ensureSheet_(active, 'BotState', STATE_HEADERS);
  ensureSheet_(active, 'Events', EVENT_HEADERS);
  ensureSheet_(active, 'Positions', POSITION_HEADERS);

  // Do not reset an existing bot's paused flag or overwrite saved snapshots.
  ensureStateValueIfMissing_('paused', 'false');
  ensureStateValueIfMissing_('strategy_state_json', '{}');
  ensureStateValueIfMissing_('snapshot_json', '{}');
  ensureStateValueIfMissing_('bot_snapshot_json', '{}');
  ensureStateValueIfMissing_('monitor_snapshot_json', '{}');
  ensureStateValueIfMissing_('updated_at', new Date().toISOString());

  active.toast('جداول Breakout V1 Dynamic بررسی و آماده شدند.', APP_NAME, 5);
  console.log('Initialized spreadsheet ID: ' + active.getId());
}

function ensureSheet_(spreadsheet, name, headers) {
  let sheet = spreadsheet.getSheetByName(name);
  if (!sheet) sheet = spreadsheet.insertSheet(name);
  if (sheet.getLastRow() === 0) {
    sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
    sheet.setFrozenRows(1);
    sheet.getRange(1, 1, 1, headers.length).setFontWeight('bold');
  } else {
    const existing = sheet.getRange(1, 1, 1, headers.length).getValues()[0].map(String);
    if (headers.some((h, i) => existing[i] !== h)) {
      throw new Error('Unexpected headers in sheet ' + name + '. Do not rename or reorder its columns.');
    }
  }
  return sheet;
}

function getSpreadsheet_() {
  const id = scriptProps_().getProperty('SPREADSHEET_ID');
  if (!id) {
    throw new Error(
      'Missing Script Property: SPREADSHEET_ID. Open the intended Google Sheet > Extensions > Apps Script, run initializeDatabase once, then update the existing Web app deployment.'
    );
  }
  try {
    return SpreadsheetApp.openById(id);
  } catch (err) {
    throw new Error(
      'Cannot open the spreadsheet configured in SPREADSHEET_ID. Verify that the ID is from the intended Google Sheet and that the script owner has access. Details: ' +
      String(err && err.message ? err.message : err).slice(0, 180)
    );
  }
}

function getSheet_(name, headers) {
  return ensureSheet_(getSpreadsheet_(), name, headers);
}

function scriptProps_() { return PropertiesService.getScriptProperties(); }
function getRequiredProperty_(key) {
  const value = scriptProps_().getProperty(key);
  if (!value) throw new Error('Missing Script Property: ' + key);
  return value;
}
function isAuthorized_(key) {
  const expected = scriptProps_().getProperty('CONTROL_PLANE_TOKEN') || '';
  return !!expected && typeof key === 'string' && key.length === expected.length && key === expected;
}
function jsonOutput_(object) {
  return ContentService.createTextOutput(JSON.stringify(object)).setMimeType(ContentService.MimeType.JSON);
}
function safeJsonParse_(value, fallback) {
  try { return JSON.parse(value || ''); } catch (_) { return fallback; }
}
function asNumberOrNull_(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
function formatNumber_(value, digits) {
  const n = asNumberOrNull_(value);
  if (n === null) return '—';
  return n.toLocaleString('en-US', { maximumFractionDigits: digits === undefined ? 6 : digits });
}
function formatTime_(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'number') {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toISOString().replace('T', ' ').replace('.000Z', ' UTC');
  }
  return String(value);
}
function sheetRowsAsObjects_(sheet, headers) {
  const values = sheet.getDataRange().getValues();
  if (values.length < 2) return [];
  const keys = values[0].map(String);
  return values.slice(1).filter(row => row.some(cell => cell !== '' && cell !== null)).map(row => {
    const object = {};
    keys.forEach((key, i) => object[key] = row[i]);
    return object;
  });
}
function setStateValuesBatch_(updates) {
  const keys = Object.keys(updates || {});
  if (!keys.length) return;
  const chunkSize = 35000;
  const prepared = [];

  // Validate every replacement before touching the existing good state.
  keys.forEach(key => {
    const value = String(updates[key]);
    const count = Math.ceil(value.length / chunkSize);
    if (count > 100) {
      throw new Error('BotState value exceeds the supported 100-chunk limit for key: ' + key);
    }
    prepared.push({ key: key, value: value, count: count });
  });

  const sheet = getSheet_('BotState', STATE_HEADERS);
  const last = sheet.getLastRow();
  const existing = last > 1 ? sheet.getRange(2, 1, last - 1, 3).getValues() : [];
  const keySet = Object.create(null);
  const prefixes = keys.map(key => key + '__chunk_');
  keys.forEach(key => keySet[key] = true);

  const rows = existing.filter(row => {
    const storedKey = String(row[0] || '');
    if (!storedKey && !String(row[1] || '') && !String(row[2] || '')) return false;
    if (keySet[storedKey]) return false;
    return !prefixes.some(prefix => storedKey.indexOf(prefix) === 0);
  });

  const now = new Date().toISOString();
  prepared.forEach(item => {
    if (item.value.length <= chunkSize) {
      rows.push([item.key, item.value, now]);
      return;
    }
    rows.push([item.key, '__CHUNKED__:' + item.count, now]);
    for (let i = 0; i < item.count; i++) {
      const suffix = ('000' + i).slice(-3);
      rows.push([item.key + '__chunk_' + suffix, item.value.slice(i * chunkSize, (i + 1) * chunkSize), now]);
    }
  });

  // One bounded read and one batch write replace multiple deleteRow/appendRow calls.
  const writeLength = Math.max(existing.length, rows.length);
  while (rows.length < writeLength) rows.push(['', '', '']);
  if (writeLength) sheet.getRange(2, 1, writeLength, 3).setValues(rows);
}

function setStateValue_(key, value) {
  const updates = {};
  updates[key] = value;
  setStateValuesBatch_(updates);
}

function ensureStateValueIfMissing_(key, defaultValue) {
  const sheet = getSheet_('BotState', STATE_HEADERS);
  const last = sheet.getLastRow();
  const rows = last > 1 ? sheet.getRange(2, 1, last - 1, 3).getValues() : [];
  for (let i = 0; i < rows.length; i++) {
    if (String(rows[i][0]) === key) return;
  }
  sheet.appendRow([key, String(defaultValue), new Date().toISOString()]);
}
function getStateValues_() {
  const rows = sheetRowsAsObjects_(getSheet_('BotState', STATE_HEADERS), STATE_HEADERS);
  const raw = {};
  rows.forEach(row => raw[String(row.key)] = String(row.value));
  const output = {};
  Object.keys(raw).forEach(key => {
    const marker = raw[key];
    if (marker.indexOf('__CHUNKED__:') === 0) {
      const count = Number(marker.slice('__CHUNKED__:'.length));
      if (!Number.isInteger(count) || count < 1 || count > 100) {
        throw new Error('Invalid chunk metadata for BotState key: ' + key);
      }
      let joined = '';
      for (let i = 0; i < count; i++) {
        const suffix = ('000' + i).slice(-3);
        const partKey = key + '__chunk_' + suffix;
        if (raw[partKey] === undefined) throw new Error('Missing BotState chunk: ' + partKey);
        joined += raw[partKey];
      }
      output[key] = joined;
    } else if (key.indexOf('__chunk_') < 0) {
      output[key] = marker;
    }
  });
  return output;
}
function getBotState_() {
  const values = getStateValues_();
  return {
    paused: values.paused === 'true' || values.paused === '1',
    strategy_state: safeJsonParse_(values.strategy_state_json, {}),
    snapshot: safeJsonParse_(values.snapshot_json, {}),
    bot_snapshot: safeJsonParse_(values.bot_snapshot_json, {}),
    monitor_snapshot: safeJsonParse_(values.monitor_snapshot_json, {}),
    updated_at: values.updated_at || null
  };
}

const REPORT_REQUESTS_PROPERTY_KEY = 'B1D_REPORT_RECENT_REQUESTS_JSON';
const REPORT_REQUEST_PROCESSING_TTL_MS = 12 * 60 * 1000;
const REPORT_REQUEST_RETENTION_MS = 48 * 60 * 60 * 1000;
const REPORT_REQUEST_HISTORY_LIMIT = 24;

function claimReportRequest_(requestId) {
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const props = scriptProps_();
    const now = Date.now();
    const parsed = safeJsonParse_(props.getProperty(REPORT_REQUESTS_PROPERTY_KEY), []);
    const records = (Array.isArray(parsed) ? parsed : []).filter(record =>
      record && record.id && now - Number(record.updated_at_ms || 0) < REPORT_REQUEST_RETENTION_MS
    );
    const existing = records.filter(record => String(record.id) === requestId).slice(-1)[0];
    if (existing && existing.status === 'done') return 'done';
    if (existing && existing.status === 'processing' &&
        now - Number(existing.updated_at_ms || 0) < REPORT_REQUEST_PROCESSING_TTL_MS) {
      return 'processing';
    }

    const remaining = records.filter(record => String(record.id) !== requestId);
    remaining.push({ id: requestId, status: 'processing', updated_at_ms: now });
    while (remaining.length > REPORT_REQUEST_HISTORY_LIMIT) remaining.shift();
    props.setProperty(REPORT_REQUESTS_PROPERTY_KEY, JSON.stringify(remaining));
    return 'claimed';
  } finally {
    lock.releaseLock();
  }
}

function finishReportRequest_(requestId, succeeded) {
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const props = scriptProps_();
    const parsed = safeJsonParse_(props.getProperty(REPORT_REQUESTS_PROPERTY_KEY), []);
    const records = Array.isArray(parsed) ? parsed : [];
    let found = false;
    const updated = records.map(record => {
      if (!record || String(record.id) !== requestId) return record;
      found = true;
      return succeeded
        ? { id: requestId, status: 'done', updated_at_ms: Date.now() }
        : null;
    }).filter(Boolean);
    if (succeeded && !found) {
      updated.push({ id: requestId, status: 'done', updated_at_ms: Date.now() });
    }
    while (updated.length > REPORT_REQUEST_HISTORY_LIMIT) updated.shift();
    props.setProperty(REPORT_REQUESTS_PROPERTY_KEY, JSON.stringify(updated));
  } finally {
    lock.releaseLock();
  }
}

function handleReport_(body) {
  body = body && typeof body === 'object' ? body : {};
  const requestId = String(body.request_id || '').trim();
  const snapshot = body.snapshot && typeof body.snapshot === 'object' ? body.snapshot : {};
  const events = Array.isArray(body.events) ? body.events.slice() : [];

  // Enforce a final lifecycle record server-side. This also repairs reports
  // from older encrypted runners that omitted run_end despite a finished snapshot.
  if (snapshot.run_finished_at &&
      !events.some(evt => evt && String(evt.kind || '') === 'run_end')) {
    const status = String(snapshot.run_status || 'unknown');
    events.push({
      kind: 'run_end',
      message: 'اجرای شبیه‌سازی داخلی پایان یافت؛ وضعیت: ' + status,
      payload: {
        status: status,
        mode: 'PAPER_SIMULATION',
        new_entries_this_run: snapshot.new_entries_this_run || 0,
        recovered_by_control_plane: true
      }
    });
  }

  const normalizedBody = { ...body, events: events };
  if (!requestId) return handleReportCore_(normalizedBody, '');

  if (!/^[A-Za-z0-9._:-]{16,128}$/.test(requestId)) {
    throw new Error('Invalid report request_id; expected 16-128 safe characters.');
  }

  const claim = claimReportRequest_(requestId);
  if (claim === 'done') {
    return jsonOutput_({
      ok: true, duplicate: true, request_id: requestId,
      idempotency_protocol: 'request_id-v1',
      delivery_metadata_saved: true, events_received: 0, events_saved: 0
    });
  }
  if (claim === 'processing') {
    return jsonOutput_({
      ok: false, retryable: true, error: 'report_in_progress', request_id: requestId
    });
  }

  try {
    const result = handleReportCore_(normalizedBody, requestId);
    finishReportRequest_(requestId, true);
    return result;
  } catch (err) {
    try { finishReportRequest_(requestId, false); }
    catch (claimError) { console.error('Could not release failed report request claim.'); }
    throw err;
  }
}

function handleReportCore_(body, requestId) {
  const events = Array.isArray(body.events) ? body.events : [];
  if (events.length > MAX_REPORT_EVENTS) {
    throw new Error(
      'Report contains ' + events.length + ' events; the supported maximum is ' + MAX_REPORT_EVENTS +
      '. No report state was committed.'
    );
  }

  const strategyState = body.strategy_state && typeof body.strategy_state === 'object' ? body.strategy_state : {};
  const snapshot = body.snapshot && typeof body.snapshot === 'object' ? body.snapshot : {};
  const reportSnapshot = JSON.parse(JSON.stringify(snapshot));
  const now = new Date().toISOString();

  // Prepare every row before writing anything. Never silently truncate events:
  // critical alerts and the final run_end event must survive a noisy market scan.
  const eventRows = events.map((evt, index) => {
    evt = evt && typeof evt === 'object' ? evt : {};
    const kind = String(evt.kind || 'event').slice(0, 100);
    const message = String(evt.message || kind).slice(0, 4000);
    const payload = evt.payload && typeof evt.payload === 'object' ? evt.payload : {};
    // Stable event IDs make partial report retries safe as well as completed retries.
    const eventId = requestId ? requestId + ':' + index : Utilities.getUuid();
    return [eventId, now, kind, message, serializeJsonCell_(payload, MAX_CELL_JSON_CHARS)];
  });

  let positionsUpdated = 0;
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    // Persist all event rows in bounded batches. No event is dropped to fit
    // an arbitrary 100-row limit; oversized payload cells are compacted safely.
    if (eventRows.length) {
      const eventsSheet = getSheet_('Events', EVENT_HEADERS);
      let rowsToAppend = eventRows;
      let alreadyPersisted = 0;
      if (requestId && eventsSheet.getLastRow() > 1) {
        // A prior attempt may have appended some batches before a transient Apps Script
        // failure. Reuse deterministic request_id:index row IDs to append only missing rows.
        const existingIds = eventsSheet.getRange(2, 1, eventsSheet.getLastRow() - 1, 1).getValues();
        const seen = Object.create(null);
        existingIds.forEach(row => { seen[String(row[0] || '')] = true; });
        rowsToAppend = eventRows.filter(row => !seen[String(row[0])]);
        alreadyPersisted = eventRows.length - rowsToAppend.length;
      }
      const firstRow = eventsSheet.getLastRow() + 1;
      for (let offset = 0; offset < rowsToAppend.length; offset += REPORT_EVENT_BATCH_SIZE) {
        const batch = rowsToAppend.slice(offset, offset + REPORT_EVENT_BATCH_SIZE);
        eventsSheet.getRange(firstRow + offset, 1, batch.length, EVENT_HEADERS.length).setValues(batch);
      }
      positionsUpdated = persistPositionEventsBatch_(events, now);
      body._event_rows_already_persisted = alreadyPersisted;
    }

    // Commit the final snapshot only after event/position persistence succeeds.
    const stateUpdates = {
      strategy_state_json: JSON.stringify(strategyState),
      snapshot_json: JSON.stringify(snapshot),
      updated_at: now
    };
    if (String(snapshot.run_mode || '') === 'position_monitor') {
      stateUpdates.monitor_snapshot_json = JSON.stringify(snapshot);
    } else {
      stateUpdates.bot_snapshot_json = JSON.stringify(snapshot);
    }
    setStateValuesBatch_(stateUpdates);
  } finally {
    lock.releaseLock();
  }

  let notificationsAttempted = 0;
  let notificationErrors = 0;
  let notificationErrorType = '';
  // Startup acknowledgements are persisted but do not make a Telegram network
  // call. The completed report contains the lifecycle events and sends one summary.
  const notificationMessage = snapshot.run_finished_at ? buildReportNotification_(events, snapshot) : '';
  if (notificationMessage) {
    notificationsAttempted = 1;
    try {
      telegramSend_(notificationMessage);
    } catch (err) {
      notificationErrors++;
      notificationErrorType = errorType_(err);
      // Do not log exception text: UrlFetch errors can include the Telegram bot URL.
      console.error('Telegram report notification failed (' + notificationErrorType + ').');
    }
  }

  const runEndCount = events.filter(evt => String((evt && evt.kind) || '') === 'run_end').length;
  const delivery = {
    report_id: makeReportId_(snapshot, events),
    request_id: requestId || null,
    idempotency_protocol: 'request_id-v1',
    recorded_at: new Date().toISOString(),
    events_received: events.length,
    events_saved: eventRows.length,
    events_appended: eventRows.length - Number(body._event_rows_already_persisted || 0),
    events_deduplicated: Number(body._event_rows_already_persisted || 0),
    positions_updated: positionsUpdated,
    run_end_events_received: runEndCount,
    run_end_events_saved: eventRows.filter(row => row[2] === 'run_end').length,
    notifications_attempted: notificationsAttempted,
    notification_errors: notificationErrors,
    notification_error_type: notificationErrorType,
    notification_status: notificationErrors ? 'failed' : (notificationsAttempted ? 'sent' : 'skipped')
  };

  let deliveryMetadataSaved = false;
  try {
    deliveryMetadataSaved = persistReportDeliveryMetadata_(reportSnapshot, delivery);
  } catch (err) {
    console.error('Could not save report-delivery metadata (' + errorType_(err) + ').');
  }

  return jsonOutput_({
    ok: true,
    ...delivery,
    delivery_metadata_saved: deliveryMetadataSaved
  });
}

function makeReportId_(snapshot, events) {
  return [
    String(snapshot.run_started_at || ''),
    String(snapshot.run_finished_at || ''),
    String(snapshot.run_mode || ''),
    String(snapshot.run_status || ''),
    String(events.length)
  ].join('|');
}

function persistReportDeliveryMetadata_(sourceSnapshot, delivery) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const stateValues = getStateValues_();
    const current = safeJsonParse_(stateValues.snapshot_json, {});
    const sameRun =
      String(current.run_started_at || '') === String(sourceSnapshot.run_started_at || '') &&
      String(current.run_finished_at || '') === String(sourceSnapshot.run_finished_at || '') &&
      String(current.run_mode || '') === String(sourceSnapshot.run_mode || '');
    if (!sameRun) {
      console.error('Report-delivery metadata skipped because a newer run snapshot is stored.');
      return false;
    }
    current.report_delivery = delivery;

    // Maintain separate latest snapshots for Bot and Position Monitor.
    // The monitor's own trading_enabled=false must not overwrite the last Bot run.
    const runSnapshotKey = String(sourceSnapshot.run_mode || '') === 'position_monitor'
      ? 'monitor_snapshot_json'
      : 'bot_snapshot_json';
    const runSnapshot = safeJsonParse_(stateValues[runSnapshotKey], {});
    const sameTypedRun =
      String(runSnapshot.run_started_at || '') === String(sourceSnapshot.run_started_at || '') &&
      String(runSnapshot.run_finished_at || '') === String(sourceSnapshot.run_finished_at || '') &&
      String(runSnapshot.run_mode || '') === String(sourceSnapshot.run_mode || '');
    const updates = {
      snapshot_json: JSON.stringify(current),
      updated_at: new Date().toISOString()
    };
    if (sameTypedRun) {
      runSnapshot.report_delivery = delivery;
      updates[runSnapshotKey] = JSON.stringify(runSnapshot);
    }
    setStateValuesBatch_(updates);
    return true;
  } finally {
    lock.releaseLock();
  }
}

function serializeJsonCell_(value, maxChars) {
  let serialized;
  try {
    serialized = JSON.stringify(value);
  } catch (_) {
    serialized = JSON.stringify({ serialization_error: true });
  }
  if (serialized === undefined) serialized = 'null';
  if (serialized.length <= maxChars) return serialized;

  let previewLength = Math.max(100, maxChars - 180);
  let compact = '';
  while (previewLength > 0) {
    compact = JSON.stringify({
      _truncated: true,
      original_characters: serialized.length,
      preview: serialized.slice(0, previewLength)
    });
    if (compact.length <= maxChars) return compact;
    previewLength -= 100;
  }
  return JSON.stringify({ _truncated: true, original_characters: serialized.length });
}

function errorType_(err) {
  return String(err && err.name ? err.name : 'Error').replace(/[^A-Za-z0-9_]/g, '').slice(0, 80) || 'Error';
}

function getNotificationPreferences_() {
  const defaults = {};
  Object.keys(NOTIFICATION_GROUPS).forEach(key => defaults[key] = true);
  const raw = scriptProps_().getProperty(TELEGRAM_NOTIFICATION_PREFS_KEY);
  if (!raw) return defaults;
  const stored = safeJsonParse_(raw, {});
  const result = Object.assign({}, defaults);
  Object.keys(NOTIFICATION_GROUPS).forEach(key => {
    if (typeof stored[key] === 'boolean') result[key] = stored[key];
  });
  return result;
}

function setNotificationPreferences_(preferences) {
  const current = getNotificationPreferences_();
  Object.keys(NOTIFICATION_GROUPS).forEach(key => {
    if (typeof preferences[key] === 'boolean') current[key] = preferences[key];
  });
  scriptProps_().setProperty(TELEGRAM_NOTIFICATION_PREFS_KEY, JSON.stringify(current));
  return current;
}

function renderNotificationPreferences_() {
  const preferences = getNotificationPreferences_();
  const lines = [
    '📢 تنظیم اعلان‌های Breakout V1 Dynamic',
    '',
    'روشن/خاموش‌کردن هر گروه فقط ارسال Telegram را تغییر می‌دهد؛ همهٔ رویدادها همچنان در Google Sheets ذخیره می‌شوند.',
    ''
  ];
  Object.keys(NOTIFICATION_GROUPS).forEach(key => {
    lines.push((preferences[key] ? '✅' : '⛔') + ' ' + key + ' — ' + NOTIFICATION_GROUPS[key].label);
    lines.push('   /notify ' + key + ' ' + (preferences[key] ? 'off' : 'on'));
  });
  lines.push('');
  lines.push('/notify all off — خاموش‌کردن همهٔ اعلان‌ها');
  lines.push('/notify all on — روشن‌کردن همهٔ اعلان‌ها');
  return lines.join('\n');
}

function notificationGroupForEvent_(kind) {
  const name = String(kind || '');
  const keys = Object.keys(NOTIFICATION_GROUPS);
  for (let i = 0; i < keys.length; i++) {
    if (NOTIFICATION_GROUPS[keys[i]].kinds.indexOf(name) >= 0) return keys[i];
  }
  return '';
}

function buildReportNotification_(events, snapshot) {
  snapshot = snapshot && typeof snapshot === 'object' ? snapshot : {};
  const diagnostics = snapshot.entry_diagnostics && typeof snapshot.entry_diagnostics === 'object'
    ? snapshot.entry_diagnostics : {};
  const marketScan = snapshot.market_scan && typeof snapshot.market_scan === 'object'
    ? snapshot.market_scan : {};
  const calmFilter = snapshot.calm_market_filter && typeof snapshot.calm_market_filter === 'object'
    ? snapshot.calm_market_filter : {};
  const priority = {
    fatal_error: 0,
    entry_execution_uncertain: 0,
    top_coins_scan_failed: 0,
    demo_execution_universe_unavailable: 0,
    demo_execution_universe_empty: 0,
    calm_market_filter_unavailable: 0,
    symbol_error: 1,
    portfolio_risk_unknown: 1,
    pending_order_preflight_failed: 1,
    entry_protection_failed: 1,
    order_unconfirmed: 1,
    recovery_flattened_unprotected: 1,
    entry_gap_immediate_close: 1,
    position_open: 2,
    position_recovered: 2,
    position_closed: 2,
    top_coins_market_scan: 3,
    entry_gap_invalidated: 2,
    market_data_gap: 1,
    paper_portfolio_summary: 4,
    calm_market_filter_passed: 3,
    calm_market_filter_blocked: 3,
    no_entry_signal: 3,
    entry_bar_already_processed: 3,
    portfolio_entry_blocked: 3,
    signal_dry_run: 3,
    order_skipped_min_qty: 3,
    order_skipped_dynamic_leverage: 3,
    order_skipped_invalid_portfolio_equity: 3,
    entry_decision_summary: 3,
    stale_signal_window: 3,
    entries_paused: 3,
    portfolio_run_summary: 4,
    position_monitor_summary: 4,
    run_start: 5,
    runner_booting: 6,
    run_end: 7
  };
  const preferences = getNotificationPreferences_();
  const indexed = (Array.isArray(events) ? events : [])
    .map((evt, index) => ({ evt: evt || {}, index: index }))
    .filter(item => {
      const kind = String(item.evt.kind || '');
      const group = notificationGroupForEvent_(kind);
      if (kind === 'calm_market_filter_blocked' &&
          Object.prototype.hasOwnProperty.call(diagnostics, 'calm_market_blocked_signals_count') &&
          Number(diagnostics.calm_market_blocked_signals_count) === 0) return false;
      return Object.prototype.hasOwnProperty.call(priority, kind) &&
        group && preferences[group] === true;
    })
    .sort((a, b) => priority[String(a.evt.kind || '')] - priority[String(b.evt.kind || '')] || a.index - b.index);
  if (!indexed.length) return '';

  // Always preserve the latest run_end when lifecycle notifications are enabled.
  const runEnd = indexed.filter(item => String(item.evt.kind || '') === 'run_end').slice(-1)[0] || null;
  const chosen = indexed
    .filter(item => String(item.evt.kind || '') !== 'run_end')
    .slice(0, 7);
  if (runEnd) chosen.push(runEnd);
  chosen.sort((a, b) => a.index - b.index);

  const lines = ['🤖 گزارش Breakout V1 Dynamic'];
  chosen.forEach(item => {
    const evt = item.evt;
    const message = String(evt.message || evt.kind || 'event').trim().slice(0, 520);
    lines.push('\n' + message);
  });

  // Include the machine-readable entry decision so a blocked gate is never
  // mistaken for a rejected signal when Pine produced no candidate at all.
  const hasEntryDiagnostics = diagnostics.raw_signal_count !== undefined ||
    marketScan.analyzed_count !== undefined || calmFilter.enabled !== undefined;
  if (hasEntryDiagnostics) {
    const rawSignals = Number(diagnostics.raw_signal_count || 0);
    const eligible = Number(diagnostics.paper_eligible_signal_count || 0);
    const blocked = Number(diagnostics.blocked_signals_count || 0);
    const calmBlocked = Number(diagnostics.calm_market_blocked_signals_count || 0);
    const newEntries = Number(diagnostics.new_entries_this_run !== undefined
      ? diagnostics.new_entries_this_run : snapshot.new_entries_this_run || 0);
    const calmStatus = calmFilter.enabled === false
      ? 'خاموش (هم‌راستا با شروط Pine)'
      : calmFilter.ready === false
        ? 'داده ناکافی/نامعتبر؛ Fail-Closed'
        : calmFilter.allowed === true
          ? 'مجاز'
          : 'مسدود';
    lines.push('\n🔎 تشخیص ورود');
    if (marketScan.requested_count !== undefined) {
      lines.push('اسکن: ' + String(marketScan.analyzed_count || 0) + '/' + String(marketScan.requested_count) +
        ' | خطای داده: ' + String(marketScan.error_count || 0));
    }
    lines.push('سیگنال خام مطابق Pine: ' + rawSignals +
      ' | کاندید ورود: ' + eligible + ' | رد/مسدودشده: ' + blocked +
      ' | مسدودشده توسط Calm: ' + calmBlocked);
    lines.push('فیلتر Calm Market: ' + calmStatus +
      (calmFilter.reason ? ' (' + String(calmFilter.reason) + ')' : ''));
    lines.push('اجازه ورود جدید: ' + (snapshot.new_entries_allowed === true ? 'بله' : 'خیر') +
      ' | Paper فعال: ' + (snapshot.paper_trading_enabled === true ? 'بله' : 'خیر') +
      ' | Pause: ' + (snapshot.paused === true ? 'بله' : 'خیر'));
    lines.push('ورودی بازشده در این اجرا: ' + newEntries);
    const pathCounts = diagnostics.entry_path_counts && typeof diagnostics.entry_path_counts === 'object'
      ? diagnostics.entry_path_counts : {};
    const pathKeys = [
      ['Calm', 'calm_market_block'], ['قبلاً پردازش‌شده', 'already_processed_bar'],
      ['سیگنال قدیمی', 'stale_signal'], ['کندل بعدی موجود نیست', 'next_candle_missing'],
      ['شکاف داده', 'candle_gap'], ['گپ نامعتبر', 'gap_invalidated'],
      ['حداقل حجم', 'minimum_qty'], ['حداقل ارزش اسمی', 'below_minimum_notional'],
      ['سقف پوزیشن', 'max_open_positions_reached'], ['بودجه ریسک', 'portfolio_risk_budget_exhausted'],
      ['بودجه ارزش اسمی', 'portfolio_notional_budget_exhausted'],
      ['پوزیشن قبلی باز', 'existing_position'], ['ورود موفق', 'opened']
    ];
    const pathSummary = pathKeys
      .map(function(item) { return item[0] + '=' + String(Number(pathCounts[item[1]] || 0)); })
      .join(' | ');
    lines.push('جزئیات مسیر ورود: ' + pathSummary);
    lines.push('سقف ورود این اجرا: ' + String(diagnostics.max_new_entries_per_run || 0) +
      ' | رسیدن به سقف: ' + (diagnostics.entry_limit_reached === true ? 'بله' : 'خیر'));
    if (rawSignals === 0) {
      lines.push('در این اجرا هیچ سیگنال خامی مطابق شروط ورود Pine تولید نشد؛ بنابراین فیلتر Calm سیگنالی را مسدود نکرد.');
    } else if (calmBlocked > 0) {
      lines.push('تعداد ' + calmBlocked + ' سیگنال واقعی به‌دلیل فیلتر Calm Market مسدود شد.');
    } else if (newEntries === 0 && snapshot.paused === true) {
      lines.push('ورودها به‌دلیل وضعیت Pause متوقف بودند.');
    } else if (newEntries === 0 && snapshot.paper_trading_enabled !== true) {
      lines.push('Paper Trading غیرفعال بود؛ سیگنال‌ها اجرا نشدند.');
    }
  }
  const hasRunStart = indexed.some(item => String(item.evt.kind || '') === 'run_start');
  if (!runEnd && !hasRunStart && preferences.lifecycle) {
    lines.push('\n⚠️ رویداد run_end در این گزارش وجود ندارد؛ وضعیت نهایی اجرا تأیید نشده است.');
  }
  if (indexed.length > chosen.length) {
    lines.push('\n… ' + (indexed.length - chosen.length) + ' رویداد مهم دیگر در تب Events ذخیره شد.');
  }
  return lines.join('\n').slice(0, 3500);
}

function saveEvent_(evt) {
  evt = evt || {};
  const kind = String(evt.kind || 'event').slice(0, 100);
  const message = String(evt.message || kind).slice(0, 4000);
  const payload = evt.payload && typeof evt.payload === 'object' ? evt.payload : {};
  const now = new Date().toISOString();
  const eventsSheet = getSheet_('Events', EVENT_HEADERS);
  eventsSheet.appendRow([Utilities.getUuid(), now, kind, message, JSON.stringify(payload)]);
  updatePositionFromEvent_(kind, payload, now);
}

function getPositionRowInfo_(positionId) {
  const sheet = getSheet_('Positions', POSITION_HEADERS);
  const last = sheet.getLastRow();
  if (last < 2) return { sheet: sheet, row: 0, object: null };
  const values = sheet.getRange(2, 1, last - 1, POSITION_HEADERS.length).getValues();
  for (let i = 0; i < values.length; i++) {
    if (String(values[i][0]) === String(positionId)) {
      const obj = {};
      POSITION_HEADERS.forEach((h, j) => obj[h] = values[i][j]);
      return { sheet: sheet, row: i + 2, object: obj };
    }
  }
  return { sheet: sheet, row: 0, object: null };
}
function savePositionRow_(info, obj) {
  const row = POSITION_HEADERS.map(h => obj[h] === undefined ? '' : obj[h]);
  if (info.row) info.sheet.getRange(info.row, 1, 1, POSITION_HEADERS.length).setValues([row]);
  else info.sheet.appendRow(row);
}
function updatePositionObjectFromEvent_(oldObject, kind, payload, now) {
  const id = payload && payload.position_id ? String(payload.position_id) : '';
  if (!id) return null;
  if (['position_open', 'position_recovered', 'position_update', 'position_snapshot', 'position_closed'].indexOf(kind) < 0) return null;

  const obj = Object.assign({}, oldObject || {});
  obj.position_id = id;
  obj.updated_at = now;
  if (!obj.created_at) obj.created_at = now;

  if (kind === 'position_open' || kind === 'position_recovered') {
    obj.symbol = payload.symbol || 'UNKNOWN';
    obj.side = payload.side || 'UNKNOWN';
    obj.status = 'OPEN';
    obj.qty = asNumberOrNull_(payload.qty);
    obj.entry_price = asNumberOrNull_(payload.entry_price);
    obj.initial_stop = asNumberOrNull_(payload.initial_stop !== undefined ? payload.initial_stop : payload.sl_px);
    obj.current_stop = asNumberOrNull_(payload.current_stop !== undefined ? payload.current_stop : (payload.exchange_stop_last !== undefined ? payload.exchange_stop_last : payload.trail));
    obj.target = payload.tp_active ? asNumberOrNull_(payload.target !== undefined ? payload.target : (payload.exchange_target_last !== undefined ? payload.exchange_target_last : payload.tp_px)) : null;
    obj.opened_at_ms = asNumberOrNull_(payload.opened_at_ms !== undefined ? payload.opened_at_ms : payload.entry_time_ms) || Date.now();
    obj.data_json = serializeJsonCell_(payload, MAX_CELL_JSON_CHARS);
  } else if (kind === 'position_update') {
    const stop = asNumberOrNull_(payload.current_stop);
    const target = asNumberOrNull_(payload.target);
    if (stop !== null) obj.current_stop = stop;
    if (target !== null) obj.target = target;
    obj.data_json = serializeJsonCell_(payload, MAX_CELL_JSON_CHARS);
  } else if (kind === 'position_snapshot') {
    const qty = asNumberOrNull_(payload.qty);
    const entry = asNumberOrNull_(payload.entry_price);
    const stop = asNumberOrNull_(payload.current_stop);
    const target = asNumberOrNull_(payload.target);
    if (qty !== null) obj.qty = qty;
    if (entry !== null) obj.entry_price = entry;
    if (stop !== null) obj.current_stop = stop;
    if (target !== null) obj.target = target;
    obj.data_json = serializeJsonCell_(payload, MAX_CELL_JSON_CHARS);
  } else if (kind === 'position_closed') {
    obj.status = 'CLOSED';
    const qty = asNumberOrNull_(payload.qty);
    const entry = asNumberOrNull_(payload.entry_price);
    const exitPrice = asNumberOrNull_(payload.exit_price);
    const closedAt = asNumberOrNull_(payload.closed_at_ms);
    const stop = asNumberOrNull_(payload.last_stop !== undefined ? payload.last_stop : payload.current_stop);
    const target = asNumberOrNull_(payload.target);
    const pnlModel = asNumberOrNull_(payload.net_pnl_model);
    const exchangePnl = asNumberOrNull_(payload.exchange_closed_pnl);
    if (qty !== null) obj.qty = qty;
    if (entry !== null) obj.entry_price = entry;
    if (exitPrice !== null) obj.exit_price = exitPrice;
    if (closedAt !== null) obj.closed_at_ms = closedAt;
    if (stop !== null) obj.current_stop = stop;
    if (target !== null) obj.target = target;
    if (pnlModel !== null) obj.net_pnl_model = pnlModel;
    if (exchangePnl !== null) obj.exchange_closed_pnl = exchangePnl;
    obj.exit_reason = payload.exit_reason || '';
    obj.data_json = serializeJsonCell_(payload, MAX_CELL_JSON_CHARS);
  }
  return obj;
}

function positionRowToObject_(row) {
  const obj = {};
  POSITION_HEADERS.forEach((header, index) => obj[header] = row[index] === undefined ? '' : row[index]);
  return obj;
}

function positionObjectToRow_(obj) {
  return POSITION_HEADERS.map(header => obj[header] === undefined ? '' : obj[header]);
}

function persistPositionEventsBatch_(events, now) {
  const relevantKinds = {
    position_open: true,
    position_recovered: true,
    position_update: true,
    position_snapshot: true,
    position_closed: true
  };
  const relevant = (Array.isArray(events) ? events : []).filter(evt =>
    evt && relevantKinds[String(evt.kind || '')] &&
    evt.payload && typeof evt.payload === 'object' && evt.payload.position_id
  );
  if (!relevant.length) return 0;

  const sheet = getSheet_('Positions', POSITION_HEADERS);
  const lastRow = sheet.getLastRow();
  const existingRows = lastRow > 1
    ? sheet.getRange(2, 1, lastRow - 1, POSITION_HEADERS.length).getValues()
    : [];
  const byId = Object.create(null);

  existingRows.forEach((row, index) => {
    const id = String(row[0] || '');
    if (!id) return;
    if (Object.prototype.hasOwnProperty.call(byId, id)) {
      throw new Error('Duplicate position_id in Positions sheet; refusing an ambiguous batch update.');
    }
    byId[id] = { existingIndex: index, row: row.slice(), isNew: false, changed: false };
  });

  const newOrder = [];
  relevant.forEach(evt => {
    const kind = String(evt.kind || '');
    const payload = evt.payload || {};
    const id = String(payload.position_id);
    let entry = byId[id];
    if (!entry) {
      entry = {
        existingIndex: -1,
        row: new Array(POSITION_HEADERS.length).fill(''),
        isNew: true,
        changed: false
      };
      byId[id] = entry;
      newOrder.push(id);
    }
    const updated = updatePositionObjectFromEvent_(positionRowToObject_(entry.row), kind, payload, now);
    if (!updated) return;
    entry.row = positionObjectToRow_(updated);
    entry.changed = true;
  });

  const changedIndexes = Object.keys(byId)
    .map(id => byId[id])
    .filter(entry => !entry.isNew && entry.changed)
    .map(entry => entry.existingIndex)
    .sort((a, b) => a - b);

  // Write adjacent changed rows together without rewriting unrelated history.
  let cursor = 0;
  while (cursor < changedIndexes.length) {
    const first = changedIndexes[cursor];
    const groupIndexes = [first];
    cursor++;
    while (cursor < changedIndexes.length && changedIndexes[cursor] === groupIndexes[groupIndexes.length - 1] + 1) {
      groupIndexes.push(changedIndexes[cursor]);
      cursor++;
    }
    const groupRows = groupIndexes.map(index => {
      const entry = Object.keys(byId).map(id => byId[id]).find(item => !item.isNew && item.existingIndex === index);
      return entry.row;
    });
    sheet.getRange(first + 2, 1, groupRows.length, POSITION_HEADERS.length).setValues(groupRows);
  }

  const newRows = newOrder.map(id => byId[id].row);
  if (newRows.length) {
    const firstNewRow = sheet.getLastRow() + 1;
    sheet.getRange(firstNewRow, 1, newRows.length, POSITION_HEADERS.length).setValues(newRows);
  }
  return changedIndexes.length + newRows.length;
}

function updatePositionFromEvent_(kind, payload, now) {
  payload = payload && typeof payload === 'object' ? payload : {};
  const id = payload.position_id ? String(payload.position_id) : '';
  if (!id) return;
  const info = getPositionRowInfo_(id);
  const updated = updatePositionObjectFromEvent_(info.object || {}, kind, payload, now);
  if (updated) savePositionRow_(info, updated);
}

function telegramSend_(text, chatIdOverride) {
  const token = getRequiredProperty_('TELEGRAM_BOT_TOKEN');
  const chatId = chatIdOverride || getRequiredProperty_('TELEGRAM_CHAT_ID');
  const input = String(text || '');
  const chunks = [];
  let remaining = input;
  while (remaining.length > 3800) {
    let splitAt = remaining.lastIndexOf('\n', 3800);
    if (splitAt < 1000) splitAt = 3800;
    chunks.push(remaining.slice(0, splitAt));
    remaining = remaining.slice(splitAt).replace(/^\n+/, '');
  }
  if (remaining.length || chunks.length === 0) chunks.push(remaining);
  let lastData = null;
  chunks.forEach(chunk => {
    const response = UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/sendMessage', {
      method: 'post', contentType: 'application/json', muteHttpExceptions: true,
      payload: JSON.stringify({ chat_id: String(chatId), text: chunk, disable_web_page_preview: true })
    });
    const data = safeJsonParse_(response.getContentText(), {});
    if (response.getResponseCode() < 200 || response.getResponseCode() >= 300 || !data.ok) {
      throw new Error('Telegram sendMessage failed with HTTP ' + response.getResponseCode() + '.');
    }
    lastData = data;
  });
  return lastData;
}

/**
 * HTML output is intentional: ContentService responses may be delivered through a
 * Google redirect (302), which some webhook clients treat as a failed delivery.
 */
function telegramWebhookAck_(text) {
  return HtmlService.createHtmlOutput(String(text || 'OK'));
}

/**
 * De-duplicate Telegram webhook retries. Telegram re-sends the same update_id when
 * it believes delivery failed; without this guard that can send /start's help text
 * repeatedly. Keep a bounded history so Script Properties stay small.
 */
function claimTelegramUpdate_(updateId) {
  if (updateId === undefined || updateId === null) return true;

  const id = String(updateId);
  const propertyKey = 'TELEGRAM_RECENT_UPDATE_IDS';
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const raw = scriptProps_().getProperty(propertyKey);
    const parsed = safeJsonParse_(raw, []);
    const recent = Array.isArray(parsed) ? parsed.map(String) : [];
    if (recent.indexOf(id) !== -1) return false;
    recent.push(id);
    while (recent.length > 150) recent.shift();
    scriptProps_().setProperty(propertyKey, JSON.stringify(recent));
    return true;
  } finally {
    lock.releaseLock();
  }
}

function handleTelegramWebhook_(e, params) {
  const secret = scriptProps_().getProperty('TELEGRAM_WEBHOOK_SECRET') || '';
  if (!secret || !params.hook || params.hook !== secret) {
    return telegramWebhookAck_('Forbidden');
  }

  let update = {};
  try {
    update = JSON.parse((e && e.postData && e.postData.contents) || '{}');
  } catch (_) {
    return telegramWebhookAck_('OK');
  }

  const message = update.message || update.edited_message;
  if (!message || !message.chat || message.chat.id === undefined || !message.text) {
    return telegramWebhookAck_('OK');
  }

  const chatId = String(message.chat.id);
  const allowedChat = scriptProps_().getProperty('TELEGRAM_CHAT_ID') || '';
  if (!allowedChat || chatId !== String(allowedChat)) {
    return telegramWebhookAck_('OK');
  }

  // Claim the update before sending a reply so webhook retries cannot spam the chat.
  try {
    if (!claimTelegramUpdate_(update.update_id)) {
      console.log('Ignoring duplicate Telegram update_id: ' + update.update_id);
      return telegramWebhookAck_('OK');
    }
  } catch (err) {
    console.error('Could not check Telegram update duplication: ' + err);
    // Continue once rather than silently dropping a user's command.
  }

  let answer = '';
  try {
    answer = executeTelegramCommand_(String(message.text).trim());
  } catch (err) {
    answer = 'خطا در خواندن اطلاعات ذخیره‌شده: ' +
      String(err && err.message ? err.message : err).slice(0, 300);
  }

  try {
    telegramSend_(answer, chatId);
  } catch (err) {
    console.error('Could not answer Telegram command (' + errorType_(err) + ').');
  }

  return telegramWebhookAck_('OK');
}

function buildStatusMessage_(state) {
  state = state && typeof state === 'object' ? state : {};
  const snap = state.snapshot && typeof state.snapshot === 'object' ? state.snapshot : {};
  const strategyState = state.strategy_state && typeof state.strategy_state === 'object' ? state.strategy_state : {};
  const ledger = strategyState.paper_simulation && typeof strategyState.paper_simulation === 'object'
    ? strategyState.paper_simulation
    : {};
  const storedBot = state.bot_snapshot && typeof state.bot_snapshot === 'object' ? state.bot_snapshot : {};
  const storedMonitor = state.monitor_snapshot && typeof state.monitor_snapshot === 'object' ? state.monitor_snapshot : {};
  const botSnap = Object.keys(storedBot).length ? storedBot : (String(snap.run_mode || '') === 'position_monitor' ? {} : snap);
  const monitorSnap = Object.keys(storedMonitor).length ? storedMonitor : (String(snap.run_mode || '') === 'position_monitor' ? snap : {});
  const paperAccount = snap.paper_account && typeof snap.paper_account === 'object'
    ? snap.paper_account
    : (botSnap.paper_account && typeof botSnap.paper_account === 'object' ? botSnap.paper_account : {});
  const diagnostics = snap.entry_diagnostics && typeof snap.entry_diagnostics === 'object'
    ? snap.entry_diagnostics
    : (botSnap.entry_diagnostics && typeof botSnap.entry_diagnostics === 'object' ? botSnap.entry_diagnostics : {});
  const limits = snap.portfolio_limits && typeof snap.portfolio_limits === 'object'
    ? snap.portfolio_limits
    : (botSnap.portfolio_limits && typeof botSnap.portfolio_limits === 'object' ? botSnap.portfolio_limits : {});
  const paperSlippageBps = snap.paper_slippage_bps !== undefined ? snap.paper_slippage_bps : botSnap.paper_slippage_bps;
  const isMonitor = String(snap.run_mode || '') === 'position_monitor';
  const calmFilter = isMonitor
    ? (botSnap.calm_market_filter && typeof botSnap.calm_market_filter === 'object' ? botSnap.calm_market_filter : {})
    : (snap.calm_market_filter && typeof snap.calm_market_filter === 'object'
        ? snap.calm_market_filter
        : (botSnap.calm_market_filter && typeof botSnap.calm_market_filter === 'object' ? botSnap.calm_market_filter : {}));
  const calmFilterStatus = calmFilter.enabled === false
    ? 'غیرفعال'
    : calmFilter.ready === false
      ? '⛔ داده ناکافی؛ ورودها Fail-Closed'
      : calmFilter.allowed === true
        ? '✅ شرایط ورود تأیید شد'
        : '⛔ ورودهای جدید مسدود';
  const boolText = value => value === null || value === undefined ? 'نامشخص' : (value ? '✅ فعال' : '⛔ غیرفعال');
  const accountLines = [
    'سرمایه اولیه: ' + (paperAccount.initial_capital !== undefined ? formatNumber_(paperAccount.initial_capital, 2) : '—') + ' USDT',
    'موجودی نقدی مدل: ' + (paperAccount.cash_balance !== undefined ? formatNumber_(paperAccount.cash_balance, 2) : '—') + ' USDT',
    'Equity مدل: ' + (paperAccount.equity !== undefined ? formatNumber_(paperAccount.equity, 2) : '—') + ' USDT',
    'PnL تحقق‌یافته: ' + (paperAccount.realized_pnl !== undefined ? formatNumber_(paperAccount.realized_pnl, 2) : '—') + ' USDT',
    'PnL شناور: ' + (paperAccount.unrealized_pnl !== undefined ? formatNumber_(paperAccount.unrealized_pnl, 2) : '—') + ' USDT',
    'کارمزد ثبت‌شده: ' + (paperAccount.fees_paid !== undefined ? formatNumber_(paperAccount.fees_paid, 4) : '—') + ' USDT',
    'پوزیشن باز: ' + (paperAccount.open_positions !== undefined ? paperAccount.open_positions : '—'),
    'معاملات بسته‌شده: ' + (paperAccount.closed_trades !== undefined ? paperAccount.closed_trades : '—') +
      ' | برد: ' + (paperAccount.wins !== undefined ? paperAccount.wins : '—') +
      ' | باخت: ' + (paperAccount.losses !== undefined ? paperAccount.losses : '—')
  ];
  const lines = [
    '📊 وضعیت Breakout V1 Dynamic — شبیه‌سازی داخلی',
    'حالت اجرا: PAPER SIMULATION (بدون سفارش‌گذاری صرافی)',
    'وضعیت آخرین اجرا: ' + (snap.run_status || 'نامشخص'),
    'نوع آخرین اجرا: ' + (isMonitor ? 'مدیریت دستی پوزیشن‌های ذخیره‌شده' : 'تحلیل و مدیریت چهارساعته'),
    'شروع: ' + formatTime_(snap.run_started_at),
    'پایان: ' + formatTime_(snap.run_finished_at),
    'منبع داده: ' + (snap.signal_data_source || botSnap.signal_data_source || 'Binance Spot public OHLCV'),
    'شبیه‌سازی ورود: ' + boolText(snap.paper_trading_enabled !== undefined ? snap.paper_trading_enabled : botSnap.paper_trading_enabled),
    'توقف ورود جدید: ' + (state.paused ? '⏸️ بله' : 'خیر'),
    '',
    '💰 حساب شبیه‌سازی',
    accountLines.join('\n'),
    '',
    '📐 آمار استراتژی',
    'سیگنال خام: ' + (diagnostics.raw_signal_count !== undefined ? diagnostics.raw_signal_count : '—'),
    'کاندید ورود شبیه‌سازی: ' + (diagnostics.paper_eligible_signal_count !== undefined ? diagnostics.paper_eligible_signal_count : '—'),
    'کاندید مسدود/ردشده: ' + (diagnostics.blocked_signals_count !== undefined ? diagnostics.blocked_signals_count : '—'),
    'فیلتر Calm Market: ' + calmFilterStatus,
    'BTC Daily ADX: ' + (calmFilter.btc_daily_adx !== undefined ? formatNumber_(calmFilter.btc_daily_adx, 2) : '—') +
      ' | حد مجاز: <' + (calmFilter.adx_max_exclusive !== undefined ? formatNumber_(calmFilter.adx_max_exclusive, 2) : '25'),
    'قدر مطلق بازده ۳۰روزه BTC: ' + (calmFilter.btc_abs_30d_return_pct !== undefined ? formatNumber_(calmFilter.btc_abs_30d_return_pct, 2) + '%' : '—') +
      ' | سقف: ' + (calmFilter.max_abs_30d_return_pct !== undefined ? formatNumber_(calmFilter.max_abs_30d_return_pct, 2) + '%' : '10%'),
    'ورودی‌های جدید در آخرین اجرا: ' + (diagnostics.new_entries_this_run !== undefined ? diagnostics.new_entries_this_run : snap.new_entries_this_run !== undefined ? snap.new_entries_this_run : '—'),
    'حداکثر پوزیشن هم‌زمان: ' + (limits.max_open_positions !== undefined ? limits.max_open_positions : '—'),
    'حداکثر ورودی در هر اجرا: ' + (limits.max_new_entries_per_run !== undefined ? limits.max_new_entries_per_run : '—'),
    'ریسک بودجه‌ای هر پوزیشن: ' + (limits.risk_per_position_pct !== undefined ? formatNumber_(limits.risk_per_position_pct, 3) + '%' : '—'),
    'سقف Notional کل: ' + (limits.portfolio_max_notional_x !== undefined ? formatNumber_(limits.portfolio_max_notional_x, 3) + 'x Equity' : '—'),
    'لغزش فرضی ورود/خروج: ' + (paperSlippageBps !== undefined ? formatNumber_(paperSlippageBps, 2) : '—') + ' bps',
    'آخرین کندل بسته‌شدهٔ 4H: ' + formatTime_(snap.last_closed_4h_bar_ms),
    'آخرین ثبت داده: ' + formatTime_(state.updated_at),
    'گزارش رویدادها: ' + (snap.report_delivery ? (snap.report_delivery.events_saved + '/' + snap.report_delivery.events_received) : 'تأیید نشده'),
    'وضعیت اعلان Telegram: ' + (snap.report_delivery ? snap.report_delivery.notification_status : 'تأیید نشده')
  ];

  const positions = ledger.positions && typeof ledger.positions === 'object' ? ledger.positions : {};
  Object.keys(positions).slice(0, 10).forEach(symbol => {
    const p = positions[symbol] || {};
    lines.push('\n' + symbol + ' — ' + (p.side || '—') +
      ' | ورود: ' + formatNumber_(p.entry_price) +
      ' | حد: ' + formatNumber_(p.trail !== undefined ? p.trail : p.sl_px) +
      ' | حجم: ' + formatNumber_(p.qty));
  });
  const ignored = Number((botSnap && botSnap.legacy_exchange_trades_ignored) || snap.legacy_exchange_trades_ignored || 0);
  if (ignored > 0) lines.push('\n⚠️ ' + ignored + ' رکورد قدیمی خارج از دفتر شبیه‌سازی شناسایی شد؛ به دفتر Paper منتقل یا مدیریت نشده است.');
  lines.push('\nقیمت‌گذاری، PnL و مدیریت حدها با OHLCV کندل‌های بسته‌شدهٔ چهارساعته انجام می‌شود؛ هیچ قیمت لحظه‌ای یا سفارش صرافی برای مدیریت پوزیشن درخواست نمی‌شود.');
  return lines.join('\n');
}
function executeTelegramCommand_(raw) {
  const parts = raw.split(/\s+/);
  const command = String(parts[0] || '').split('@')[0].toLowerCase();
  const args = parts.slice(1);
  if (command === '/start' || command === '/help') {
    return '🤖 کنترل Breakout V1 Dynamic — شبیه‌سازی داخلی\n\n/status — آخرین وضعیت حساب Paper\n/positions — پوزیشن‌های باز شبیه‌سازی‌شده\n/trades [تعداد] — معاملات بسته‌شده\n/trades page [شماره] — صفحه تاریخچه\n/events [تعداد] — رویدادهای اخیر\n/events page [شماره] — صفحه رویدادها\n/notifications — نمایش تنظیمات اعلان‌ها\n/notify <گروه> on|off — روشن/خاموش‌کردن یک گروه اعلان\n/notify all on|off — روشن/خاموش‌کردن همهٔ اعلان‌ها\n/pause — توقف ورودهای جدید\n/resume — فعال‌کردن ورودهای جدید\n\nگروه‌ها: critical, trades, market, execution, summary, lifecycle';
  }
  if (command === '/status') {
    return buildStatusMessage_(getBotState_());
  }
  if (command === '/notifications' || command === '/notify' && !args.length) {
    return renderNotificationPreferences_();
  }
  if (command === '/notify') {
    const group = String(args[0] || '').toLowerCase();
    const requested = String(args[1] || '').toLowerCase();
    if (!['on', 'off'].includes(requested) || !group) {
      return 'فرمت فرمان: /notify <critical|trades|market|execution|summary|lifecycle|all> on|off';
    }
    const enabled = requested === 'on';
    const preferences = getNotificationPreferences_();
    if (group === 'all') {
      Object.keys(NOTIFICATION_GROUPS).forEach(key => preferences[key] = enabled);
    } else if (Object.prototype.hasOwnProperty.call(NOTIFICATION_GROUPS, group)) {
      preferences[group] = enabled;
    } else {
      return 'گروه ناشناخته است. از /notifications برای دیدن گروه‌های مجاز استفاده کن.';
    }
    setNotificationPreferences_(preferences);
    return 'تنظیم اعلان‌ها ذخیره شد.\n\n' + renderNotificationPreferences_();
  }
  if (command === '/positions') {
    const rows = sheetRowsAsObjects_(getSheet_('Positions', POSITION_HEADERS), POSITION_HEADERS)
      .filter(p => String(p.status) === 'OPEN').sort((a, b) => Number(b.opened_at_ms || 0) - Number(a.opened_at_ms || 0)).slice(0, 20);
    if (!rows.length) return 'هیچ پوزیشن بازی در پایگاه داده ثبت نشده است.';
    return '📍 پوزیشن‌های باز ثبت‌شده در Google Sheets\n\n' + rows.map((p, i) => {
      const d = safeJsonParse_(p.data_json, {});
      const mark = asNumberOrNull_(d.last_mark_price);
      const entry = asNumberOrNull_(p.entry_price);
      const qty = asNumberOrNull_(p.qty);
      const signedPnl = mark !== null && entry !== null && qty !== null
        ? (String(p.side) === 'Buy' ? (mark - entry) * qty : (entry - mark) * qty)
        : null;
      return (i + 1) + ') ' + p.symbol + ' ' + p.side + ' — PAPER\n' +
        'حجم: ' + formatNumber_(p.qty) + ' | ورود: ' + formatNumber_(p.entry_price) + '\n' +
        'حد ضرر اولیه: ' + formatNumber_(p.initial_stop) + ' | حد فعلی: ' + formatNumber_(p.current_stop) + '\n' +
        'حد سود مدل: ' + formatNumber_(p.target) + '\n' +
        'آخرین Close کندل 4H: ' + formatNumber_(mark) + '\n' +
        'PnL شناور مدل: ' + formatNumber_(signedPnl, 4) + ' USDT\n' +
        'زمان ورود: ' + formatTime_(p.opened_at_ms) + '\nشناسه: ' + p.position_id;
    }).join('\n\n');
  }
  if (command === '/trades') {
    const pageMode = String(args[0] || '').toLowerCase() === 'page';
    const page = pageMode ? Math.max(1, parseInt(args[1] || '1', 10) || 1) : 1;
    const n = pageMode ? 20 : Math.min(30, Math.max(1, parseInt(args[0] || '10', 10) || 10));
    const all = sheetRowsAsObjects_(getSheet_('Positions', POSITION_HEADERS), POSITION_HEADERS)
      .filter(p => String(p.status) === 'CLOSED').sort((a, b) => Number(b.closed_at_ms || 0) - Number(a.closed_at_ms || 0));
    if (!all.length) return 'هنوز معامله بسته‌شده‌ای در پایگاه داده ثبت نشده است.';
    const pages = Math.max(1, Math.ceil(all.length / n));
    const rows = all.slice((page - 1) * n, page * n);
    if (!rows.length) return 'این صفحه خالی است؛ تعداد کل صفحات: ' + pages;
    return '📚 تاریخچه معاملات بسته‌شده — صفحه ' + page + '/' + pages + '\nنمایش ' + rows.length + ' مورد از ' + all.length + '\n\n' + rows.map((p, i) =>
      ((page - 1) * n + i + 1) + ') ' + p.symbol + ' ' + p.side + '\nورود: ' + formatNumber_(p.entry_price) + ' → خروج: ' + formatNumber_(p.exit_price) + '\n' +
      'حجم: ' + formatNumber_(p.qty) + ' | سود/زیان خالص مدل: ' + formatNumber_(p.net_pnl_model, 4) + ' USDT\n' +
      'علت خروج: ' + (p.exit_reason || '—') + '\nبسته‌شدن: ' + formatTime_(p.closed_at_ms)
    ).join('\n\n');
  }
  if (command === '/events') {
    const pageMode = String(args[0] || '').toLowerCase() === 'page';
    const page = pageMode ? Math.max(1, parseInt(args[1] || '1', 10) || 1) : 1;
    const n = pageMode ? 20 : Math.min(30, Math.max(1, parseInt(args[0] || '10', 10) || 10));
    const all = sheetRowsAsObjects_(getSheet_('Events', EVENT_HEADERS), EVENT_HEADERS).sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
    const pages = Math.max(1, Math.ceil(all.length / n));
    const rows = all.slice((page - 1) * n, page * n);
    if (!rows.length) return 'رویدادی در این صفحه ثبت نشده است.';
    return '🧾 رویدادها — صفحه ' + page + '/' + pages + '\n\n' + rows.map(e => '[' + e.created_at + '] ' + e.kind + '\n' + e.message).join('\n\n');
  }
  if (command === '/pause' || command === '/resume') {
    const lock = LockService.getScriptLock();
    lock.waitLock(15000);
    try {
      const paused = command === '/pause';
      setStateValue_('paused', paused ? 'true' : 'false');
      const message = paused ? 'کاربر ورودهای جدید را با /pause متوقف کرد.' : 'کاربر ورودهای جدید را با /resume فعال کرد.';
      saveEvent_({ kind: paused ? 'manual_pause' : 'manual_resume', message: message, payload: {} });
      return paused
        ? '⏸️ ورودهای جدید در اجرای بعدی متوقف می‌شوند. مدیریت پوزیشن‌های شبیه‌سازی‌شده در اجرای بعدی Bot و با کندل بسته‌شدهٔ چهارساعته ادامه می‌یابد.'
        : '▶️ ورودهای جدید در اجرای بعدی دوباره فعال می‌شوند.';
    } finally { lock.releaseLock(); }
  }
  return 'فرمان ناشناخته است. از /help استفاده کن.';
}
