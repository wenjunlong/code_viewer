<script setup lang="ts">
defineProps<{ status: string }>()

const labels: Record<string, string> = {
  valid: '有效', stale: '已过期', generating: '生成中', failed: '失败', missing: '未生成',
  complete: '完整', partial: '部分', unavailable: '不可读取',
  available: '可用', unsupported: '不支持', not_configured: '未配置',
  queued: '排队中', running: '分析中', succeeded: '已完成', cancelled: '已取消',
  exhausted: '已耗尽', contradicted: '有反证', supported: '已证实',
  certain: '确定', declared: '已声明', possible: '可能', unknown: '未知',
}
</script>

<template>
  <span class="status-badge" :class="`status-${status}`">{{ labels[status] ?? status }}</span>
</template>
