import { chatAPI as server } from './endpoints'
import { replayAPI } from './replay'

export { ApiError } from './client'
export const isPlayback = import.meta.env.MODE === 'pages'
export const chatAPI = isPlayback ? replayAPI : server
