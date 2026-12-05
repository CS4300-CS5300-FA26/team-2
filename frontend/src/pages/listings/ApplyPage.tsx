import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { apiGet } from "../../api/client";
import Button from "../../components/Button";
import Card from "../../components/Card";
import { errorText, useAuthRedirect } from "./shared";
import "./listings.css";

type ApplyCheck = { status: "ok" | "broken" | "missing"; url: string; title: string; company: string };

/**
 * Where the Apply button lands. Asks the server whether the job's link works, then either
 * sends you on to the employer or explains why it can't.
 */
export default function ApplyPage() {
  const { id } = useParams();
  const authRedirect = useAuthRedirect();
  const [result, setResult] = useState<ApplyCheck | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    apiGet<ApplyCheck>(`/api/listings/${id}/apply/`)
      .then((r) => {
        setResult(r);
        // replace (not assign) so Back doesn't land on this page again
        if (r.status === "ok") window.location.replace(r.url);
      })
      .catch((e) => { if (!authRedirect(e)) setError(errorText(e)); });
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

  if (!result || result.status === "ok") {
    return (
      <div className="apply-page">
        <p role="status" className="muted">{result ? "Taking you to the employer..." : "Checking the application link..."}</p>
        {result && <p className="muted"><a href={result.url}>Not redirected? Open the link</a></p>}
      </div>
    );
  }

  const missing = result.status === "missing";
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
          {!missing && <Button onClick={() => window.location.assign(result.url)}>Try the link anyway</Button>}
        </div>
      </Card>
    </div>
  );
}
