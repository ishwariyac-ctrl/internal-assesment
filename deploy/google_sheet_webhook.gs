/**
 * Bull Online Assessment -> Google Sheet results feed.
 *
 * Setup (once):
 *  1. Open your Google Sheet. Extensions > Apps Script. Paste this whole file. Save.
 *  2. Change SECRET below to a long random text. Put the same text in the app's .env as SHEET_WEBHOOK_SECRET.
 *  3. Deploy > New deployment > type "Web app". Execute as: Me. Who has access: Anyone. Deploy, authorise.
 *  4. Copy the Web app URL into the app's .env as SHEET_WEBHOOK_URL. Restart the app.
 *
 * The app sends one row per candidate after every submitted test. Rows are matched on the Email column,
 * so a candidate has one row that fills up as they finish tests.
 */
var SECRET = 'CHANGE-THIS-TO-A-LONG-RANDOM-TEXT';
var SHEET_NAME = '';   // leave blank to use the first tab, or type the tab name
var HEADERS = ['Updated', 'Name', 'Phone', 'Bull Registered ID', 'Email', 'Aptitude', 'Mindset Quiz',
               'Engineering GK Quiz', 'Technical (Mechanical / Electrical / Electronics)', 'Overall %', 'Status', 'Summary'];
var EMAIL_COL = 5;

function doPost(e) {
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var data = JSON.parse(e.postData.contents);
    if (data.secret !== SECRET) return reply_({ ok: false, error: 'bad secret' });
    var r = data.row || {};
    if (!r.email) return reply_({ ok: false, error: 'no email' });

    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var sh = SHEET_NAME ? ss.getSheetByName(SHEET_NAME) : ss.getSheets()[0];
    if (sh.getLastRow() === 0) {
      sh.getRange(1, 1, 1, HEADERS.length).setValues([HEADERS]).setFontWeight('bold').setBackground('#c8102e').setFontColor('#ffffff');
      sh.setFrozenRows(1);
    }
    var values = [r.updated, r.name, r.phone, r.bull_id, r.email, r.aptitude, r.mindset, r.gk, r.technical, r.overall, r.status];
    var link = '=HYPERLINK("' + String(r.summary_link).replace(/"/g, '""') + '","View summary")';

    var last = sh.getLastRow(), row = 0;
    if (last > 1) {
      var emails = sh.getRange(2, EMAIL_COL, last - 1, 1).getValues();
      for (var i = 0; i < emails.length; i++) {
        if (String(emails[i][0]).toLowerCase() === String(r.email).toLowerCase()) { row = i + 2; break; }
      }
    }
    var action = row ? 'updated' : 'added';
    if (!row) row = last + 1;
    // Phone and Bull ID as text so a leading 0 or + is kept
    sh.getRange(row, 3, 1, 2).setNumberFormat('@');
    sh.getRange(row, 1, 1, values.length).setValues([values]);
    sh.getRange(row, HEADERS.length).setFormula(link);
    return reply_({ ok: true, action: action });
  } catch (err) {
    return reply_({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function doGet() { return reply_({ ok: true, info: 'Bull assessment results feed is running.' }); }

function reply_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
