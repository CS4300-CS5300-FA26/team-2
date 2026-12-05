import type { RouteObject } from "react-router-dom";
import FeedPage from "./FeedPage";
import SavedPage from "./SavedPage";
import ApplyPage from "./ApplyPage";

const routes: RouteObject[] = [
  { path: "/feed", element: <FeedPage />, handle: { nav: "Feed", protected: true, order: 10 } },
  { path: "/saved", element: <SavedPage />, handle: { nav: "Saved", protected: true, order: 20 } },
  // no nav link: reached from a listing's Apply button
  { path: "/apply/:id", element: <ApplyPage />, handle: { protected: true } },
];

export default routes;
