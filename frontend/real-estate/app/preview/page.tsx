"use client"

export default function PreviewDashboard() {
  return (
    <div className="min-h-screen bg-dark-50 p-4 sm:p-8 text-white">
      <h1 className="text-3xl font-bold mb-4">Overview</h1>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div className="bg-dark-200 p-6 rounded-xl border border-dark-300">
          <h2 className="text-xl font-semibold mb-2">Summary A</h2>
          <p>Items: 0</p>
          <p>Average: 0</p>
        </div>
        <div className="bg-dark-200 p-6 rounded-xl border border-dark-300">
          <h2 className="text-xl font-semibold mb-2">Summary B</h2>
          <p>Active: 0</p>
          <p>New: 0</p>
        </div>
      </div>
    </div>
  )
}