import { useState } from "react";
import type { FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, apiPost } from "../../api/client";
import { useAuth } from "../../auth";
import type { User } from "../../auth";
import Alert from "../../components/Alert";
import Button from "../../components/Button";
import Card from "../../components/Card";
import Field from "../../components/Field";
import PageHeader from "../../components/PageHeader";

/** View and edit your profile. A changed email has to be verified again (US1.3 flow). */
export default function AccountPage() {
  const nav = useNavigate();
  const { user, setUser } = useAuth();
  const [errors, setErrors] = useState<Record<string, string[]>>({});
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  const err = (name: string) => errors[name]?.join(" ");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setErrors({});
    setSaved(false);
    const data = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>;
    try {
      const { user: updated } = await apiPost<{ user: User }>("/api/auth/account", data);
      setUser(updated);
      // a new email is unverified until the emailed code is entered
      if (!updated.email_verified) nav("/signup/verify", { replace: true });
      else setSaved(true);
    } catch (e2) {
      setErrors(
        e2 instanceof ApiError && Object.keys(e2.fieldErrors).length
          ? e2.fieldErrors
          : { __all__: ["Something went wrong. Try again."] },
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Your account" subtitle="Your profile and the email we use for alerts and verification." />
      <Card>
        <form className="bare" onSubmit={submit}>
          {err("__all__") && <Alert>{err("__all__")}</Alert>}
          {saved && <Alert kind="success">Saved.</Alert>}
          <Field label="Username" name="username" value={user.username} readOnly hint="Your username can't be changed." />
          <Field label="First name" name="first_name" autoComplete="given-name" required defaultValue={user.first_name} error={err("first_name")} />
          <Field label="Last name" name="last_name" autoComplete="family-name" required defaultValue={user.last_name} error={err("last_name")} />
          <Field
            label="Email"
            name="email"
            type="email"
            autoComplete="email"
            required
            defaultValue={user.email}
            error={err("email")}
            hint="Alerts and verification codes go here. If you change it, we'll email a code to confirm the new address."
          />
          <Button variant="primary" type="submit" disabled={busy}>{busy ? "Saving..." : "Save changes"}</Button>
        </form>
      </Card>
    </>
  );
}
