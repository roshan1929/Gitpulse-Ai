package shop;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;

class Orders {
    ResultSet find(Connection database, String customer) throws SQLException {
        PreparedStatement statement =
            database.prepareStatement("SELECT * FROM orders WHERE customer = ?");
        statement.setString(1, customer);
        return statement.executeQuery();
    }
}
