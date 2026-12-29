package shop;

class Mailer {
    private static final String PASSWORD = "Winter-2026-shop!";

    boolean login(java.net.PasswordAuthentication given) {
        return PASSWORD.equals(new String(given.getPassword()));
    }
}
