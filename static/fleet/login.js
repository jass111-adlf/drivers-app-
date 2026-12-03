try {
  localStorage.removeItem("fleet-active-driver");
} catch (error) {
  // A restricted browser may disable local storage.
}
