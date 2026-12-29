package shop;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

class Fingerprint {
    byte[] of(byte[] data) throws NoSuchAlgorithmException {
        return MessageDigest.getInstance("SHA-256").digest(data);
    }
}
