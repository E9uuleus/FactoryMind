/** 工作台只有一个入口。刷新只读取服务端会话，不从链接执行任务。 */
import { createRouter, createWebHashHistory, createWebHistory, type RouteRecordRaw } from 'vue-router'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'home',
    component: () => import('../modules/chat/Workbench.vue'),
  },
]

const history = import.meta.env.MODE === 'pages' ? createWebHashHistory() : createWebHistory()
export default createRouter({ history, routes })
