import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
// T-079: the views behind lazy imports keep their styles here, in the order they had in one bundle, so the cascade
// and the first paint of every view stay exactly the same. Only their JavaScript loads later.
import './guide.css';
import './risk-views.css';
import './premium.css';
import './overview.css';
import './processing.css';
import './test-runs.css';
import './agents.css';
import App from './App';
import { ToastProvider } from './Toast';
import '../shared/cards.css';
import './dashboard.css';
import './risk.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ToastProvider>
      <App />
    </ToastProvider>
  </StrictMode>,
);
