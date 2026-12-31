import { lazy } from "react";
import type { ComponentType, LazyExoticComponent, ReactElement } from "react";

import { useCompany } from "./company/CompanyContext";
import MenuRoute from "./pages/MenuRoute";

/** Halaman dev. Kunci = segmen pertama path; modul bisnis lewat `MenuRoute` (ADR 0021 §6). */
const devPages: Record<string, LazyExoticComponent<ComponentType>> = {
  _catalog: lazy(() => import("./pages/Catalog")),
  _records: lazy(() => import("./pages/Records")),
};
const authPages: Record<string, LazyExoticComponent<ComponentType>> = {
  "/login": lazy(() => import("./pages/auth/Login")),
  "/mfa": lazy(() => import("./pages/auth/Mfa")),
  "/forgot-password": lazy(() => import("./pages/auth/ForgotPassword")),
  "/reset-password": lazy(() => import("./pages/auth/ResetPassword")),
  "/accept-invite": lazy(() => import("./pages/auth/AcceptInvite")),
  "/signup": lazy(() => import("./pages/auth/Signup")),
};
const SelectTenant = lazy(() => import("./pages/auth/SelectTenant"));
const Profile = lazy(() => import("./pages/auth/Profile"));
const Sessions = lazy(() => import("./pages/auth/Sessions"));
const Notifications = lazy(() => import("./pages/Notifications"));
const NotificationPreferences = lazy(() => import("./pages/NotificationPreferences"));
const RecycleBin = lazy(() => import("./pages/RecycleBin"));
const ExchangeRates = lazy(() => import("./pages/ExchangeRates"));
const Companies = lazy(() => import("./pages/Companies"));
const Modules = lazy(() => import("./pages/Modules"));
const Plan = lazy(() => import("./pages/Plan"));
const ApprovalFlows = lazy(() => import("./pages/ApprovalFlows"));
const Approvals = lazy(() => import("./pages/Approvals"));
const Branches = lazy(() => import("./pages/Branches"));
const Warehouses = lazy(() => import("./pages/Warehouses"));
const AccountingPeriods = lazy(() => import("./pages/AccountingPeriods"));
const Numbering = lazy(() => import("./pages/Numbering"));
const CustomFields = lazy(() => import("./pages/CustomFields"));
const AuditLog = lazy(() => import("./pages/AuditLog"));
const IamRoles = lazy(() => import("./pages/IamRoles"));
const IamMembers = lazy(() => import("./pages/IamMembers"));
const Home = lazy(() => import("./pages/Home"));

/** Halaman dev yang sengaja tidak memerlukan login. */
export const isOpenDevRoute = (path: string): boolean => path.split("/")[1] === "_catalog" || path.split("/")[1] === "_records";

/** `Modules` menerima company aktif dari konteks (kolom company tampil bila ada). */
function ModulesRoute() {
  const { companyId } = useCompany();
  return <Modules companyId={companyId} />;
}

export function renderRoute(path: string): ReactElement {
  const Auth = authPages[path];
  if (Auth) return <Auth />;
  if (path === "/select-tenant") return <SelectTenant />;
  if (path === "/account/profile") return <Profile />;
  if (path === "/account/sessions") return <Sessions />;
  if (path === "/notifications") return <Notifications />;
  if (path === "/approvals") return <Approvals />;
  if (path === "/audit") return <AuditLog />;
  if (path === "/iam/roles") return <IamRoles />;
  if (path === "/iam/members") return <IamMembers />;
  if (path === "/recycle-bin") return <RecycleBin />;
  if (path === "/settings/approval-flows") return <ApprovalFlows />;
  if (path === "/settings/modules") return <ModulesRoute />;
  if (path === "/settings/plan") return <Plan />;
  if (path === "/org/companies") return <Companies />;
  if (path === "/settings/exchange-rates") return <ExchangeRates />;
  if (path === "/settings/numbering") return <Numbering />;
  if (path === "/accounting/periods") return <AccountingPeriods />;
  if (path === "/settings/custom-fields") return <CustomFields />;
  if (path === "/org/branches") return <Branches />;
  if (path === "/org/warehouses") return <Warehouses />;
  if (path === "/notifications/preferences") return <NotificationPreferences />;
  const seg = path.split("/")[1] ?? "";
  const Page = path === "/" ? Home : (devPages[seg] ?? MenuRoute);
  return <Page />;
}
