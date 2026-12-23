import '@/styles/globals.scss';
import '@/styles/layout.scss';
import '@/styles/dashboard.scss';
import '@/styles/heatmap.scss';
import '@/styles/stock-detail.scss';
import Navigation from '@/components/Navigation';

export const metadata = {
  title: 'Market Monitor — Indian equities',
  description: 'Compare sector returns, tag forecasts and screener results.',
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>
        <Navigation />
        <main className="workspace">{children}</main>
      </body>
    </html>
  );
}
