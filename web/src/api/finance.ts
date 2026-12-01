import { client } from './client'
import type { Invoice } from './types'

export function listInvoices() {
  return client.get<Invoice[]>('/invoices').then((r) => r.data)
}

export interface InvoiceMonthlySummary {
  month: string
  // pricing_errors 非空 = 当月保费金额不可信（有人定不出价），必须显示并禁用申请。
  // 后端 POST /invoices 也会在 account='premium' 时复核并 409，前端禁用只是少一次往返。
  premium: { amount: number; invoiced: boolean; pricing_errors: string[] }
  usage: { amount: number; invoiced: boolean }
}
export function getInvoiceMonthlySummary(enterpriseId: number) {
  return client.get<InvoiceMonthlySummary>('/invoices/monthly-summary', { params: { enterprise_id: enterpriseId } }).then((r) => r.data)
}

export interface InvoiceTitleHistory {
  title: string
  tax_no: string
}
export function getInvoiceTitles(enterpriseId: number) {
  return client.get<InvoiceTitleHistory[]>('/invoices/titles', { params: { enterprise_id: enterpriseId } }).then((r) => r.data)
}

export function createInvoice(data: { enterprise_id: number; account: 'premium' | 'usage'; invoice_type?: string; amount: number; title: string; tax_no?: string; email?: string }) {
  return client.post<Invoice>('/invoices', data).then((r) => r.data)
}

export function updateInvoiceStatus(id: number, status: string) {
  return client.patch<Invoice>(`/invoices/${id}`, { status }).then((r) => r.data)
}

export function uploadInvoiceDocument(id: number, file: File) {
  const formData = new FormData()
  formData.append('file', file)
  return client.post<Invoice>(`/invoices/${id}/document/upload`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  }).then((r) => r.data)
}

export function createPayment(data: { enterprise_id: number; account: 'premium' | 'usage'; amount: number }) {
  return client.post('/payments', data).then((r) => r.data)
}

export function reconcilePayments() {
  return client.get('/payments/reconcile').then((r) => r.data)
}

export const INVOICE_STATUS_TEXT: Record<string, string> = {
  pending: '待审核',
  approved: '已审核',
  issued: '已开票',
  rejected: '已驳回',
}
