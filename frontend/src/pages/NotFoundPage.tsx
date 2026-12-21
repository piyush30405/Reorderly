import { Link } from "react-router";

export function NotFoundPage() {
  return (
    <section aria-labelledby="page-title" className="space-y-3">
      <h1 id="page-title" className="text-2xl font-semibold tracking-tight">
        Page not found
      </h1>
      <p className="text-muted-foreground text-sm">The page you requested does not exist.</p>
      <Link to="/" className="text-primary text-sm font-medium underline underline-offset-4">
        Go to Overview
      </Link>
    </section>
  );
}
