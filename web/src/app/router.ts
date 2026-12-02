import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router';
import ToolkitHomeView from '../views/ToolkitHomeView.vue';
import { isModuleEnabled } from './modules';

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'home',
    component: ToolkitHomeView,
    beforeEnter: (to) =>
      isModuleEnabled('registration') && typeof to.query.session === 'string'
        ? { name: 'registration-new', query: { session: to.query.session } }
        : true,
  },
];

if (isModuleEnabled('registration')) {
  routes.push(
    {
      path: '/registration',
      name: 'registration-new',
      component: () => import('../views/HomeRouteView.vue'),
    },
    {
      path: '/registration/:sessionId',
      name: 'registration',
      component: () => import('../views/LegacyWorkbenchView.vue'),
      props: (route) => ({ sessionId: route.params.sessionId, apiVersion: 'v2' }),
    },
  );
}

if (isModuleEnabled('streaming')) {
  routes.push(
    {
      path: '/streaming',
      name: 'streaming',
      component: () => import('../views/streaming/StreamingView.vue'),
    },
    {
      path: '/streaming/:taskId',
      name: 'streaming-task',
      component: () => import('../views/streaming/StreamingView.vue'),
    },
  );
}

if (isModuleEnabled('merge')) {
  routes.push(
    {
      path: '/merge',
      name: 'merge',
      component: () => import('../views/merge/MergeView.vue'),
    },
    {
      path: '/merge/:taskId',
      name: 'merge-task',
      component: () => import('../views/merge/MergeView.vue'),
    },
  );
}

if (isModuleEnabled('editor')) {
  routes.push(
    {
      path: '/editor',
      name: 'editor',
      component: () => import('../views/editor/EditorView.vue'),
    },
    {
      path: '/editor/:taskId',
      name: 'editor-task',
      component: () => import('../views/editor/EditorView.vue'),
    },
  );
}

if (isModuleEnabled('gim')) {
  routes.push({
    path: '/gim',
    name: 'gim',
    props: { gimMode: true },
    component: () => import('../views/viewer/ViewerView.vue'),
  });
}

if (isModuleEnabled('viewer')) {
  routes.push({
    path: '/viewer',
    name: 'viewer',
    component: () => import('../views/viewer/ViewerView.vue'),
  });
}

export const router = createRouter({
  history: createWebHistory(),
  routes,
});
