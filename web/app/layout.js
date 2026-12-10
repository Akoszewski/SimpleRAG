import "./style.css";

export const metadata = {
  title: "Czytelnia",
  description: "Pytania do dokumentów PDF i artykułów",
};

export default function Layout({ children }) {
  return (
    <html lang="pl">
      <body>{children}</body>
    </html>
  );
}
