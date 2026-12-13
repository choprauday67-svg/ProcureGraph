import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import Dashboard from "@/pages/Dashboard";
import Landing from "@/pages/Landing";
import Onboarding from "@/pages/Onboarding";
import { usePath } from "@/lib/router";
import "./index.css";

function App() {
  const path = usePath();
  if (path.startsWith("/app")) return <Dashboard />;
  if (path.startsWith("/start")) return <Onboarding />;
  return <Landing />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
