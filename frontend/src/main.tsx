import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "@/api/client";
import Dashboard from "@/pages/Dashboard";
import Landing from "@/pages/Landing";
import Onboarding from "@/pages/Onboarding";
import { navigate, usePath } from "@/lib/router";
import "./index.css";

/** The workspace is per person: only mount it (and its data requests) once we know who is signed in. */
function SignedIn({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<"checking" | "in">("checking");
  useEffect(() => {
    let live = true;
    api
      .me()
      .then(() => live && setState("in"))
      .catch(() => live && navigate("/start", { replace: true }));
    return () => {
      live = false;
    };
  }, []);
  if (state === "checking") return <div className="h-dvh bg-canvas" aria-busy="true" />;
  return <>{children}</>;
}

function App() {
  const path = usePath();
  if (path.startsWith("/app"))
    return (
      <SignedIn>
        <Dashboard />
      </SignedIn>
    );
  if (path.startsWith("/start")) return <Onboarding />;
  return <Landing />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
