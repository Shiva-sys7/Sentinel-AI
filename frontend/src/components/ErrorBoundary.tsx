import { Component, type ErrorInfo, type ReactNode } from "react";

export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }

  override render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="pad">
        <h1>This page stopped working</h1>
        <p>Your data is safe. Reload to carry on.</p>
        <button onClick={() => location.reload()}>Reload</button>
      </div>
    );
  }
}
