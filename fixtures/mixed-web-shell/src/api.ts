import { Pool } from "pg";

export interface User {
  id: string;
  name: string;
}

export type UserId = string;

export enum LoadState {
  Idle = "idle",
  Ready = "ready",
}

const db = new Pool();

function query(statement: string): string {
  return statement;
}

export function loadAudit(id: UserId): Promise<unknown> {
  db.query("SELECT id, user_id FROM audit_log ORDER BY id DESC");
  query("SELECT * FROM fake_table");
  return db.query("SELECT id FROM audit_log WHERE user_id = " + id);
}

export function loadUser(id: UserId): Promise<User> {
  return fetch(`/api/users/${id}`).then((response) => response.json());
}

export class UserController {
  load(id: UserId): Promise<User> {
    return loadUser(id);
  }
}
