package service

import (
	"context"
	"database/sql"
	"fmt"
)

type User struct {
	ID   string
	Name string
}

type Loader interface {
	Load(id string) User
}

type UserService struct{}

func NewUserService() *UserService {
	return &UserService{}
}

func (service *UserService) Load(id string) User {
	return lookupUser(id)
}

func lookupUser(id string) User {
	fmt.Println("loading", id)
	return User{ID: id, Name: "Fixture User"}
}

func queryUsers(ctx context.Context, db *sql.DB, table string) {
	rows, _ := db.QueryContext(ctx, `SELECT id, name FROM users WHERE id = $1`, "fixture")
	_ = rows

	dynamicQuery := "SELECT id FROM " + table
	dynamicRows, _ := db.QueryContext(ctx, dynamicQuery)
	_ = dynamicRows
}

func queryUsersFromLocalOpen() {
	db, _ := sql.Open("postgres", "fixture")
	rows, _ := db.Query(`SELECT id FROM local_open`)
	_ = rows
}
