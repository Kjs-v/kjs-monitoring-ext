import { Component, type ErrorInfo, type ReactNode } from "react";
import { session } from "../auth";

/** A render error shows this instead of a blank page. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="mx-auto mt-16 max-w-md rounded-md border border-red-200 bg-red-50 px-5 py-4 text-sm text-red-700">
        <div className="font-medium">Something went wrong on this page.</div>
        <div className="mt-1 break-words text-xs text-red-600">{this.state.error.message}</div>
        <div className="mt-3 flex gap-2">
          <button className="btn-secondary" onClick={() => window.location.reload()}>
            Reload
          </button>
          <button
            className="btn-secondary"
            onClick={() => {
              session.clear();
              window.location.hash = "#/login";
              this.setState({ error: null });
            }}
          >
            Sign in again
          </button>
        </div>
      </div>
    );
  }
}
