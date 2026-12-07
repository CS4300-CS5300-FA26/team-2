import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { apiGet } from "../../api/client";
import Button from "../../components/Button";
import Card from "../../components/Card";
import { errorText, useAuthRedirect } from "./shared";
import "./listings.css";

type ApplyCheck = { status: "ok" | "broken" | "missing"; url: string; title: string; company: string };

// The URL comes from a third-party job feed via our server: only ever navigate to http(s).
// (new URL() also rejects garbage; javascript:, data: and the like are refused.)
export function safeWebUrl(url: string): string | null {
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
  } catch {
    return null;
  }
}

/**
 * Where the Apply button lands. Asks the server whether the job's link works, then either
 * sends you on to the employer or explains why it can't.
 */
export default function ApplyPage() {
  const { id } = useParams();
  const authRedirect = useAuthRedirect();
  const [result, setResult] = useState<ApplyCheck | null>(null);
  const [error, setError] = useState("");
  const target = result ? safeWebUrl(result.url) : null;

  useEffect(() => {
    let stale = false;  // ignore the answer if we left this job's page before it came back
    setResult(null);
    setError("");
    apiGet<ApplyCheck>(`/api/listings/${id}/apply/`)
      .then((r) => {
        if (stale) return;
        setResult(r);
        // replace (not assign) so Back doesn't land on this page again
        const safe = r.status === "ok" ? safeWebUrl(r.url) : null;
        if (safe) window.location.replace(safe);
      })
      .catch((e) => { if (!stale && !authRedirect(e)) setError(errorText(e)); });
    return () => { stale = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  if (error) {
    return (
      <div className="apply-page">
        <Card>
          <h1>Couldn't check this job</h1>
          <p role="alert">{error}</p>
          <div className="apply-actions"><Link className="btn btn-primary" to="/feed">Back to the feed</Link></div>
        </Card>
      </div>
    );
  }

  // an "ok" answer with an unsafe URL is treated like a broken link, never navigated
  if (!result || (result.status === "ok" && target)) {
    return (
      <div className="apply-page">
        <p role="status" className="muted">{result ? "Taking you to the employer..." : "Checking the application link..."}</p>
        {target && <p className="muted"><a href={target}>Not redirected? Open the link</a></p>}
      </div>
    );
  }

  const missing = result.status === "missing";
  const tryAnyway = !missing && target;
  return (
    <div className="apply-page">
      <Card>
        <h1>{missing ? "No application link for this job" : "This application link isn't working"}</h1>
        <p className="apply-job">{result.title} at {result.company}</p>
        <p className="muted">
          {missing
            ? "The job listing doesn't include a link to apply."
            : "The employer's page didn't load, so the job may have been taken down or moved."}
          {" "}Try searching for the role on {result.company}'s careers page.
        </p>
        <div className="apply-actions">
          <Link className="btn btn-primary" to="/feed">Back to the feed</Link>
          <Link className="btn" to="/saved">Saved jobs</Link>
          {tryAnyway && <Button onClick={() => window.location.assign(tryAnyway)}>Try the link anyway</Button>}
        </div>
      </Card>
    </div>
  );
}
