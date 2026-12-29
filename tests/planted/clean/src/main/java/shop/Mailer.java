package shop;

class Mailer {
    boolean login(java.net.PasswordAuthentication given) {
        return System.getenv("MAIL_PASSWORD").equals(new String(given.getPassword()));
    }
}
