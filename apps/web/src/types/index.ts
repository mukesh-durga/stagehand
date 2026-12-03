/** Connection status used for backend/database health indicators. */
export type ServiceStatus = "unknown" | "checking" | "online" | "offline";

export interface HealthResponse {
  status: string;
}

export interface DbHealthResponse {
  status: string;
  database?: string;
  detail?: string;
}

// --- auth (Milestone 20) ---

export interface AuthUser {
  id: string;
  name: string;
  email: string;
  role?: "user" | "admin";
  created_at: string;
}

/** The refresh token is never in the body: it is an HttpOnly cookie. */
export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  csrf_token: string;
  user: AuthUser;
}

export interface AuthSessionInfo {
  id: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  user_agent: string | null;
  ip: string | null;
  current: boolean;
}

export interface SignupPayload {
  name: string;
  email: string;
  password: string;
  /** Required when the deployment runs with SIGNUP_MODE=invite. */
  invite_code?: string;
}

export interface SigninPayload {
  email: string;
  password: string;
}

export * from "./workflow";
export * from "./multimodal";
