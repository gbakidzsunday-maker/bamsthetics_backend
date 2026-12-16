/**
 * Bamsthetics.ng mailer — Google Apps Script web app.
 *
 * Setup (once):
 *  1. script.google.com → New project → paste this file as Code.gs
 *  2. Project Settings → Script properties → add  SHARED_SECRET = <long random string>
 *     (the same value goes in the backend's APPS_SCRIPT_SECRET)
 *  3. Deploy → New deployment → type: Web app
 *       Execute as: Me
 *       Who has access: Anyone            (the shared secret protects it)
 *  4. Copy the /exec URL into the backend's APPS_SCRIPT_URL
 *
 * Limits: a personal Google account can send about 100 emails a day;
 * Google Workspace accounts about 1,500 a day. OTP and reset emails count.
 */

var FROM_NAME = 'Bamsthetics.ng';

function doPost(e) {
  try {
    var body = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('SHARED_SECRET');
    if (!secret || body.secret !== secret) {
      return reply({ ok: false, error: 'unauthorized' });
    }
    if (!body.to || !body.subject) {
      return reply({ ok: false, error: 'to and subject are required' });
    }
    var options = { name: FROM_NAME };
    if (body.html) {
      options.htmlBody = body.html;
    }
    MailApp.sendEmail(body.to, body.subject, body.text || '', options);
    return reply({ ok: true });
  } catch (err) {
    return reply({ ok: false, error: String(err) });
  }
}

function doGet() {
  return reply({ ok: true, service: 'bamsthetics-mailer' });
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

/** Run once from the editor to approve the MailApp permission. */
function testSend() {
  MailApp.sendEmail(Session.getActiveUser().getEmail(), 'Bamsthetics mailer test', 'It works.');
}
