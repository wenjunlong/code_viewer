import { createRouter, createWebHistory } from 'vue-router'
import ProjectsView from './views/ProjectsView.vue'
import ProjectShell from './views/ProjectShell.vue'
import OverviewView from './views/OverviewView.vue'
import DataObjectsView from './views/DataObjectsView.vue'
import DataObjectView from './views/DataObjectView.vue'
import FlowsView from './views/FlowsView.vue'
import FlowView from './views/FlowView.vue'
import ChangesView from './views/ChangesView.vue'
import InsightIssuesView from './views/InsightIssuesView.vue'
import InvestigationsView from './views/InvestigationsView.vue'
import SettingsView from './views/SettingsView.vue'

export default createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/projects' },
    { path: '/projects', component: ProjectsView },
    {
      path: '/projects/:projectId',
      component: ProjectShell,
      children: [
        { path: '', redirect: (to) => `/projects/${to.params.projectId}/overview` },
        { path: 'overview', component: OverviewView },
        { path: 'data', component: DataObjectsView },
        { path: 'data/:objectId', component: DataObjectView },
        { path: 'flows', component: FlowsView },
        { path: 'flows/:flowId', component: FlowView },
        { path: 'changes', component: ChangesView },
        { path: 'issues', component: InsightIssuesView },
        { path: 'investigations', component: InvestigationsView },
        { path: 'settings', component: SettingsView },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/projects' },
  ],
  scrollBehavior: () => ({ top: 0 }),
})
