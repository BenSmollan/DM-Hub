import React from 'react';
import ReactDOM from 'react-dom/client';
import '@fontsource-variable/fraunces/full.css';
import '@fontsource-variable/fraunces/full-italic.css';
import '@fontsource/alegreya-sans/400.css';
import '@fontsource/alegreya-sans/500.css';
import '@fontsource/alegreya-sans/700.css';
import '@fontsource/alegreya-sans/800.css';
import '@fontsource/alegreya-sans/400-italic.css';
import '@fontsource/alegreya/400-italic.css';
import '@fontsource/alegreya/500-italic.css';
import App from './App';
import PlayerScreen from './PlayerScreen';
import './styles.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {window.location.pathname.startsWith('/table') ? <PlayerScreen /> : <App />}
  </React.StrictMode>,
);
