import type { RouteObject } from "react-router-dom";
import AccountPage from "./AccountPage";

// No nav link: the signed-in name in the top bar links here.
const routes: RouteObject[] = [
  { path: "/account", element: <AccountPage />, handle: { protected: true } },
];
export default routes;
