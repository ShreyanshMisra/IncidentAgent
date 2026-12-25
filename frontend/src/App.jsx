import { Link, NavLink, Route, Routes } from "react-router-dom";
import { Session } from "./components/Session";
import Gate from "./pages/Gate";
import IncidentDetail from "./pages/IncidentDetail";
import IncidentList from "./pages/IncidentList";
import NewIncident from "./pages/NewIncident";
import Outage from "./pages/Outage";
import Outages from "./pages/Outages";
import "./App.css";

export default function App() {
  return (
    <Session>
      <header className="topbar">
        <Link to="/" className="brand">
          Incident Agent
        </Link>
        <nav>
          <NavLink to="/" end>
            Incidents
          </NavLink>
          <NavLink to="/gate">Change check</NavLink>
          <NavLink to="/outages">Real outages</NavLink>
        </nav>
        <Link to="/new" className="btn btn-small">
          New incident
        </Link>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<IncidentList />} />
          <Route path="/new" element={<NewIncident />} />
          <Route path="/gate" element={<Gate />} />
          <Route path="/outages" element={<Outages />} />
          <Route path="/outages/:id" element={<Outage />} />
          <Route path="/incidents/:id" element={<IncidentDetail />} />
          <Route
            path="*"
            element={
              <>
                <h1>Page not found</h1>
                <p>
                  <Link to="/">Go to incidents</Link>
                </p>
              </>
            }
          />
        </Routes>
      </main>
      <footer>
        <span>The incidents are made up, apart from the real outages, which are rebuilt from public reports.</span>
        <a href="https://github.com/ShreyanshMisra/IncidentAgent">Source on GitHub</a>
      </footer>
    </Session>
  );
}
