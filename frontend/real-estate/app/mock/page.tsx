"use client"

export default function MockDashboard() {
  return (
    <div className="min-h-screen bg-dark-50 p-8 text-white">
      <h1 className="text-3xl font-bold mb-4">Real estate</h1>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div className="bg-dark-200 p-6 rounded-xl border border-dark-300">
          <h2 className="text-xl font-semibold mb-2">Properties Overview</h2>
          <p>Properties: 0 </p>
          <p>Average Price: 0</p>
        </div>
        <div className="bg-dark-200 p-6 rounded-xl border border-dark-300">
          <h2 className="text-xl font-semibold mb-2">Clients Overview</h2>
          <p>Active Clients: 0</p>
          <p>New Leads: 0</p>
        </div>
      </div>
    </div>
  )
}
