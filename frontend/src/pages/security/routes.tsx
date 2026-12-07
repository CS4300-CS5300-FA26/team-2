import type { RouteObject } from "react-router-dom";
import SecurityPage from "./SecurityPage";

const routes: RouteObject[] = [
  { path: "/security", element: <SecurityPage />, handle: { nav: "Security", protected: true, order: 90 } },
];
export default routes;
