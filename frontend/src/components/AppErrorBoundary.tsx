import { Component, type ErrorInfo, type ReactNode } from "react";

interface AppErrorBoundaryProps {
  children: ReactNode;
}

interface AppErrorBoundaryState {
  hasError: boolean;
}

/**
 * Top-level error boundary.
 *
 * Without it, an exception thrown while rendering any component unmounts the whole React
 * tree and leaves a blank page. This shows a recoverable fallback instead. Error details
 * are logged to the console, never rendered, so internals are not shown to users.
 */
export class AppErrorBoundary extends Component<AppErrorBoundaryProps, AppErrorBoundaryState> {
  state: AppErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): AppErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("Unhandled error while rendering the application", error, info.componentStack);
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }
    return (
      <main className="bg-background text-foreground flex min-h-svh items-center justify-center p-6">
        <section
          role="alert"
          aria-labelledby="app-error-title"
          className="bg-card max-w-md space-y-4 rounded-lg border p-6 text-center"
        >
          <h1 id="app-error-title" className="text-xl font-semibold">
            Something went wrong
          </h1>
          <p className="text-muted-foreground text-sm">
            Reorderly hit an unexpected error and could not display this page. Reloading
            usually fixes it. If it keeps happening, check that the backend is running.
          </p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="bg-primary text-primary-foreground focus-visible:ring-ring rounded-md px-4 py-2 text-sm font-medium outline-none focus-visible:ring-2"
          >
            Reload page
          </button>
        </section>
      </main>
    );
  }
}
