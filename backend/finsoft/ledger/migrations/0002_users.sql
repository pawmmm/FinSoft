-- People who sign in. Passwords are stored only as scrypt hashes; raising session_version ends every
-- session the user has (password change, sign-out everywhere).
CREATE TABLE users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- sign-in name
  password TEXT NOT NULL,                     -- scrypt$N$r$p$salt$hash (base64)
  role TEXT NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'viewer', 'accountant')),
  session_version INTEGER NOT NULL DEFAULT 1,
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
