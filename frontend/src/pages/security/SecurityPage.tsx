import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, apiGet, apiPost } from "../../api/client";
import Alert from "../../components/Alert";
import Button from "../../components/Button";
import Card from "../../components/Card";
import Field from "../../components/Field";
import PageHeader from "../../components/PageHeader";

const message = (err: unknown) =>
  (err instanceof ApiError && Object.values(err.fieldErrors).flat()[0]) || "Something went wrong. Try again.";

// US1.5: turn two-step login (a code from an authenticator app) on or off.
export default function SecurityPage() {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [setup, setSetup] = useState<{ secret: string; qr: string } | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiGet<{ enabled: boolean }>("/api/auth/mfa").then((r) => setEnabled(r.enabled)).catch(() => setError("Couldn't load your settings."));
  }, []);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  // asks for the password again, so a stolen logged-in session can't set it up on someone else's phone
  const start = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const password = String(new FormData(e.currentTarget).get("password") ?? "");
    run(async () => setSetup(await apiPost<{ secret: string; qr: string }>("/api/auth/mfa/setup", { password })));
  };

  const submitCode = (path: string, done: string) => (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const code = String(new FormData(e.currentTarget).get("code") ?? "");
    run(async () => {
      const r = await apiPost<{ enabled: boolean }>(path, { code });
      setEnabled(r.enabled);
      setSetup(null);
      setNotice(done);
    });
  };

  const codeField = <Field label="6-digit code from the app" name="code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} required />;

  return (
    <div className="stack">
      <PageHeader title="Security" subtitle="Two-step login: after your password, also enter a code from an authenticator app on your phone." />
      {error && <Alert>{error}</Alert>}
      {notice && <Alert kind="success">{notice}</Alert>}
      {enabled === null ? (
        !error && <p className="muted" role="status">Loading...</p>
      ) : enabled ? (
        <Card>
          <p><strong>Two-step login is on.</strong> You'll be asked for a code from your app every time you log in.</p>
          <form className="bare" onSubmit={submitCode("/api/auth/mfa/disable", "Two-step login is off.")}>
            {codeField}
            <Button variant="danger" type="submit" disabled={busy}>Turn off</Button>
          </form>
        </Card>
      ) : setup ? (
        <Card>
          <p>1. Scan this with an authenticator app (Google Authenticator, Microsoft Authenticator, Authy...).</p>
          <img src={setup.qr} alt="QR code to add Pathfinder to your authenticator app" width={180} height={180} />
          <p className="muted">Can't scan? Enter this key in the app instead: <code>{setup.secret}</code></p>
          <p>2. Type the 6-digit code the app shows.</p>
          <form className="bare" onSubmit={submitCode("/api/auth/mfa/enable", "Two-step login is on. You'll need a code from your app next time you log in.")}>
            {codeField}
            <Button variant="primary" type="submit" disabled={busy}>Turn on</Button>
          </form>
        </Card>
      ) : (
        <Card>
          <p><strong>Two-step login is off.</strong> Turn it on so a stolen password alone isn't enough to get into your account.</p>
          {/* own key so React doesn't reuse the "Turn off" code box (and the typed code) as the password box */}
          <form key="setup" className="bare" onSubmit={start}>
            <Field label="Your password" name="password" type="password" autoComplete="current-password" required />
            <Button variant="primary" type="submit" disabled={busy}>Set up two-step login</Button>
          </form>
        </Card>
      )}
    </div>
  );
}
