import type { User } from "../api/types";

export const roleLabels: Record<User["role"], string> = {
  user: "普通用户",
  admin: "管理员",
  admin_demo: "Admin (Demo)",
};

export function canViewAdmin(user: User | null) {
  return user?.role === "admin" || user?.role === "admin_demo";
}

export function homePath(user: User) {
  return canViewAdmin(user) ? "/admin" : "/app/chat";
}
